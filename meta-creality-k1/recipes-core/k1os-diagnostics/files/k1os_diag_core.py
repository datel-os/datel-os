# k1os_diag_core: pure-Python (stdlib only) diagnostics for Datel OS.
#
# Shared by the Moonraker component (k1os_diagnostics.py) and the CLI
# (k1os-diag).  It has no printer or Moonraker dependencies so the whole
# pipeline can be tested on a build host:
#   * resonance CSV parsing: Kalico's calibration_data/resonances format
#     (freq,psd_x,psd_y,psd_z,psd_xyz,accel_per_hz[,shaper(freq)...]) and raw
#     accelerometer data (time,accel_x,accel_y,accel_z)
#   * PSD analysis: peak frequencies with parabolic interpolation, rough
#     shaper frequency candidates, X/Y spectrum comparison metrics
#   * SVG graph output without matplotlib
#   * bed mesh statistics and advice (replaces BED_MESH_CHECK)
#   * status summary building and text formatting
#
# zklippy (Kalico's host ported to Zig) has no numpy/matplotlib and does not
# load Python extras, so everything here uses the standard library only.
#
# MIT License, part of Datel OS.  The CSV column layouts and the shaper ratios
# were derived from Kalico/Klipper's shaper_calibrate.py / resonance_tester.py
# (GPL-3.0, Dmitry Butyugin); no code was copied from them.
from __future__ import annotations

import datetime
import json
import math
import os
import re
import time
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

try:  # array keeps large raw accelerometer logs small in memory
    from array import array as _array
except Exception:  # pragma: no cover - array is in python3-core
    _array = None  # type: ignore

VERSION = "1.0.0"

# Analysis band defaults.  Klipper's TEST_RESONANCES sweeps 5 Hz to the
# configured max_freq (default 135 Hz on Kalico); the saved CSV goes further.
DEFAULT_MIN_FREQ = 5.0
DEFAULT_MAX_FREQ = 150.0

# Bed mesh defaults for the K1C (0.35 mm peak-to-peak is a common "level the
# bed" rule of thumb; thresholds are configurable).
MESH_DEFAULTS: Dict[str, float] = {
    "warn_range": 0.35,
    "warn_deviation": 0.20,
    "spot_threshold": 0.10,
    "adjacent_threshold": 0.15,
}

# Rough shaper-frequency multipliers relative to the primary resonance, as
# seen in Klipper's calibrate_shaper output (zv/mzv cancel at the peak, ei
# about 1.2x, 2hump_ei about 1.5x, 3hump_ei about 1.8x).  These are only
# starting points; SHAPER_CALIBRATE fits the real residual vibrations.
SHAPER_RATIOS: List[Tuple[str, float]] = [
    ("zv", 1.0),
    ("mzv", 1.0),
    ("ei", 1.2),
    ("2hump_ei", 1.5),
    ("3hump_ei", 1.8),
]


class DiagError(Exception):
    """Base error for diagnostics failures (safe to show to the user)."""


class CSVFormatError(DiagError):
    """A resonance CSV is malformed or unsupported."""


class AnalysisError(DiagError):
    """The spectrum could not be analysed."""


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------


def utc_now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _as_float(value: Any, default: Optional[float] = None) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return default
    try:
        out = float(value)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(out):
        return default
    return out


def _fmt(value: Optional[float], digits: int = 3, signed: bool = False) -> str:
    if value is None:
        return "n/a"
    if signed:
        return ("%+." + str(digits) + "f") % value
    return ("%." + str(digits) + "f") % value


def _xml_escape(text: Any) -> str:
    return (
        str(text)
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


# ---------------------------------------------------------------------------
# Resonance CSV parsing
# ---------------------------------------------------------------------------

_PSD_COLUMNS = ("psd_x", "psd_y", "psd_z")
_KNOWN_COLUMNS = ("freq", "psd_x", "psd_y", "psd_z", "psd_xyz", "accel_per_hz")


def detect_axis(path: str) -> str:
    """Best-effort axis label from a Klipper CSV file name.

    resonances_x_20261226_120000.csv        -> X
    calibration_data_y_k1os_...csv          -> Y
    raw_data_x_adxl345_20261226_120000.csv  -> X
    resonances_axis=1.000,1.000_...csv      -> 1.000,1.000
    """
    base = os.path.basename(path)
    stem = base[:-4] if base.lower().endswith(".csv") else base
    low = stem.lower()
    for prefix in ("calibration_data_", "resonances_", "raw_data_"):
        if low.startswith(prefix):
            rest = stem[len(prefix):]
            token = rest.split("_", 1)[0]
            tlow = token.lower()
            if tlow in ("x", "y"):
                return token.upper()
            if tlow.startswith("axis="):
                return token[5:]
            if token:
                return token
    match = re.search(r"(?:^|_)([xy])(?=_|$)", stem, re.IGNORECASE)
    if match:
        return match.group(1).upper()
    if stem.lower() in ("x", "y"):
        return stem.upper()
    return "resonance"


def _read_csv_lines(path: str) -> List[str]:
    try:
        with open(path, "r", encoding="utf-8-sig", errors="replace") as handle:
            raw_lines = handle.readlines()
    except OSError as exc:
        raise CSVFormatError("cannot read %s: %s" % (os.path.basename(path), exc))
    lines = []
    for line in raw_lines:
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        lines.append(line)
    return lines


def _parse_resonance_csv(path: str) -> Dict[str, Any]:
    lines = _read_csv_lines(path)
    if len(lines) < 3:
        raise CSVFormatError(
            "%s: need a header and at least two data rows" % os.path.basename(path)
        )
    header = [part.strip() for part in lines[0].split(",")]
    lower = [part.lower() for part in header]
    if "freq" not in lower:
        raise CSVFormatError(
            "%s: missing 'freq' column (not a resonance CSV?)" % os.path.basename(path)
        )
    idx: Dict[str, int] = {}
    for name in _KNOWN_COLUMNS:
        if name in lower:
            idx[name] = lower.index(name)
    present_psd = [name for name in _PSD_COLUMNS if name in idx]
    if "psd_xyz" not in idx and not present_psd:
        raise CSVFormatError(
            "%s: no PSD columns (expected psd_x/psd_y/psd_z/psd_xyz)"
            % os.path.basename(path)
        )
    embedded: List[str] = []
    for raw_name, low_name in zip(header, lower):
        if low_name in _KNOWN_COLUMNS:
            continue
        if raw_name and "(" in raw_name and raw_name.endswith(")"):
            embedded.append(raw_name)
    freqs: List[float] = []
    comps: Dict[str, List[float]] = {"x": [], "y": [], "z": []}
    combined: List[float] = []
    accel_per_hz: Optional[float] = None
    ncols = len(header)

    def value_at(parts: Sequence[str], name: str, lineno: int) -> float:
        raw = parts[idx[name]].strip()
        try:
            val = float(raw)
        except ValueError:
            raise CSVFormatError(
                "%s line %d: invalid number for %s: %r"
                % (os.path.basename(path), lineno, name, raw)
            )
        if not math.isfinite(val):
            raise CSVFormatError(
                "%s line %d: non-finite value for %s"
                % (os.path.basename(path), lineno, name)
            )
        return val

    for lineno, line in enumerate(lines[1:], start=2):
        parts = line.split(",")
        if len(parts) < ncols:
            raise CSVFormatError(
                "%s line %d: expected %d columns, got %d"
                % (os.path.basename(path), lineno, ncols, len(parts))
            )
        if len(parts) > ncols:
            raise CSVFormatError(
                "%s line %d: expected %d columns, got %d"
                % (os.path.basename(path), lineno, ncols, len(parts))
            )
        freq = value_at(parts, "freq", lineno)
        if freq < 0.0:
            raise CSVFormatError(
                "%s line %d: negative frequency %.3f"
                % (os.path.basename(path), lineno, freq)
            )
        if freqs and freq <= freqs[-1]:
            raise CSVFormatError(
                "%s line %d: frequencies must be strictly increasing (%.3f after %.3f)"
                % (os.path.basename(path), lineno, freq, freqs[-1])
            )
        vals = {}
        for axis_name in ("x", "y", "z"):
            col = "psd_" + axis_name
            val = value_at(parts, col, lineno) if col in idx else 0.0
            if val < 0.0:
                raise CSVFormatError(
                    "%s line %d: negative %s %.3e"
                    % (os.path.basename(path), lineno, col, val)
                )
            comps[axis_name].append(val)
            vals[axis_name] = val
        if "psd_xyz" in idx:
            total = value_at(parts, "psd_xyz", lineno)
            if total < 0.0:
                raise CSVFormatError(
                    "%s line %d: negative psd_xyz %.3e"
                    % (os.path.basename(path), lineno, total)
                )
        else:
            total = vals["x"] + vals["y"] + vals["z"]
        combined.append(total)
        if "accel_per_hz" in idx and accel_per_hz is None:
            accel_per_hz = value_at(parts, "accel_per_hz", lineno)
        freqs.append(freq)

    return {
        "format": "resonance_csv",
        "freqs": freqs,
        "psd_x": comps["x"],
        "psd_y": comps["y"],
        "psd_z": comps["z"],
        "combined": combined,
        "accel_per_hz": accel_per_hz,
        "embedded_shapers": embedded,
        "rows": len(freqs),
    }


def _parse_raw_csv(path: str, max_rows: int = 2000000) -> Dict[str, Any]:
    name = os.path.basename(path)
    if _array is not None:
        data: Dict[str, Any] = {k: _array("d") for k in ("t", "x", "y", "z")}
    else:  # pragma: no cover
        data = {k: [] for k in ("t", "x", "y", "z")}
    truncated = False
    saw_header = False
    lineno = 0
    count = 0
    last_t: Optional[float] = None
    try:
        with open(path, "r", encoding="utf-8-sig", errors="replace") as handle:
            for raw_line in handle:
                lineno += 1
                line = raw_line.strip()
                if not line or line.startswith("#"):
                    continue
                low = line.lower()
                if not saw_header and ("time" in low and "accel" in low and
                                       not re.match(r"^[-+0-9.]", line)):
                    saw_header = True
                    continue
                parts = [part.strip() for part in line.split(",")]
                if len(parts) < 4:
                    raise CSVFormatError(
                        "%s line %d: expected time,accel_x,accel_y,accel_z"
                        % (name, lineno)
                    )
                try:
                    t = float(parts[0])
                    ax = float(parts[1])
                    ay = float(parts[2])
                    az = float(parts[3])
                except ValueError:
                    raise CSVFormatError(
                        "%s line %d: invalid number in raw accelerometer data"
                        % (name, lineno)
                    )
                if not (math.isfinite(t) and math.isfinite(ax) and
                        math.isfinite(ay) and math.isfinite(az)):
                    raise CSVFormatError(
                        "%s line %d: non-finite value in raw accelerometer data"
                        % (name, lineno)
                    )
                if last_t is not None and t <= last_t:
                    raise CSVFormatError(
                        "%s line %d: timestamps must be strictly increasing"
                        % (name, lineno)
                    )
                last_t = t
                data["t"].append(t)
                data["x"].append(ax)
                data["y"].append(ay)
                data["z"].append(az)
                count += 1
                if count >= max_rows:
                    truncated = True
                    break
    except OSError as exc:
        raise CSVFormatError("cannot read %s: %s" % (name, exc))

    if count < 256:
        raise CSVFormatError(
            "%s: raw accelerometer data needs at least 256 samples (got %d)"
            % (name, count)
        )
    # Estimate the sample rate from a median of early timestamp differences
    # (robust against one odd timestamp).
    times = data["t"]
    top = min(count, 1001)
    diffs = [times[i] - times[i - 1] for i in range(1, top)]
    diffs = [d for d in diffs if d > 0.0]
    if not diffs:
        raise CSVFormatError("%s: timestamps do not advance" % name)
    diffs.sort()
    dt = diffs[len(diffs) // 2]
    fs = 1.0 / dt if dt > 0.0 else 0.0
    if not math.isfinite(fs) or fs < 20.0 or fs > 200000.0:
        raise CSVFormatError(
            "%s: implausible sample rate %.2f Hz (time column in seconds?)"
            % (name, fs)
        )
    return {
        "format": "raw_data",
        "fs": fs,
        "data": data,
        "rows": count,
        "truncated": truncated,
        "accel_per_hz": None,
        "embedded_shapers": [],
    }


def parse_resonance_csv(path: str) -> Dict[str, Any]:
    """Parse a resonance/calibration CSV (PSD format) or raw accelerometer CSV."""
    name = os.path.basename(path)
    first = None
    try:
        with open(path, "r", encoding="utf-8-sig", errors="replace") as handle:
            for raw_line in handle:
                stripped = raw_line.strip()
                if not stripped or stripped.startswith("#"):
                    continue
                first = stripped
                break
    except OSError as exc:
        raise CSVFormatError("cannot read %s: %s" % (name, exc))
    if not first:
        raise CSVFormatError("%s: empty CSV file" % name)
    parts = [part.strip() for part in first.split(",")]
    lower = [part.lower() for part in parts]
    if "freq" in lower and any("psd" in item for item in lower):
        return _parse_resonance_csv(path)
    if "time" in lower and any("accel" in item for item in lower):
        return _parse_raw_csv(path)
    # Raw data is written with only comment lines (#time,accel_x,...) before
    # the numeric rows, so the first visible line can already be data.
    looks_numeric = len(parts) >= 4
    if looks_numeric:
        try:
            for part in parts[:4]:
                float(part)
        except ValueError:
            looks_numeric = False
    if looks_numeric:
        return _parse_raw_csv(path)
    raise CSVFormatError(
        "%s: unrecognised CSV header (expected freq,psd_* or raw time,accel_* data)"
        % name
    )


# ---------------------------------------------------------------------------
# FFT / Welch PSD for raw accelerometer data
# ---------------------------------------------------------------------------


def _fft_inplace(values: List[complex]) -> None:
    n = len(values)
    j = 0
    for i in range(1, n):
        bit = n >> 1
        while j & bit:
            j ^= bit
            bit >>= 1
        j ^= bit
        if i < j:
            values[i], values[j] = values[j], values[i]
    length = 2
    while length <= n:
        angle = -2.0 * math.pi / length
        wlen = complex(math.cos(angle), math.sin(angle))
        half = length >> 1
        for start in range(0, n, length):
            w = 1.0 + 0.0j
            end = start + half
            for idx in range(start, end):
                u = values[idx]
                v = values[idx + half] * w
                values[idx] = u + v
                values[idx + half] = u - v
                w *= wlen
        length <<= 1


def _prev_pow2(n: int) -> int:
    if n < 1:
        return 1
    return 1 << (n.bit_length() - 1)


def _decimate(values: Sequence[float], factor: int) -> List[float]:
    if factor <= 1:
        return [float(v) for v in values]
    out: List[float] = []
    n = len(values)
    for start in range(0, n - factor + 1, factor):
        total = 0.0
        for idx in range(start, start + factor):
            total += values[idx]
        out.append(total / factor)
    return out


def _welch_psd(samples: Sequence[float], fs: float, nfft: int) -> List[float]:
    n = len(samples)
    half = nfft >> 1
    bins = half + 1
    mean = sum(samples) / float(n)
    window = [
        0.5 - 0.5 * math.cos(2.0 * math.pi * i / (nfft - 1)) for i in range(nfft)
    ]
    wsum = sum(w * w for w in window)
    scale = 2.0 / (fs * wsum)
    step = max(1, nfft // 2)
    acc = [0.0] * bins
    segments = 0
    start = 0
    while start + nfft <= n:
        buf = [
            complex((samples[start + i] - mean) * window[i], 0.0)
            for i in range(nfft)
        ]
        _fft_inplace(buf)
        for k in range(bins):
            re_k = buf[k].real
            im_k = buf[k].imag
            acc[k] += re_k * re_k + im_k * im_k
        segments += 1
        start += step
    if segments == 0:
        raise AnalysisError("raw data too short for FFT")
    inv = scale / segments
    return [v * inv for v in acc]


def raw_to_spectrum(raw: Dict[str, Any], target_fs: float = 640.0,
                    nfft_pref: int = 2048) -> Dict[str, Any]:
    """Turn raw accelerometer samples into PSD bins (Welch, Hann window).

    The samples are boxcar-decimated to about target_fs first: resonances of
    interest are below 200 Hz, so this keeps the pure-Python FFT fast on the
    K1's 912 MHz CPU while staying well above the frequencies analysed.
    """
    fs = float(raw["fs"])
    data = raw["data"]
    n = len(data["t"])
    factor = max(1, int(fs / target_fs)) if fs > target_fs else 1
    eff_fs = fs / factor
    dec = {axis: _decimate(data[axis], factor) for axis in ("x", "y", "z")}
    n_dec = len(dec["x"])
    if n_dec < 256:
        raise AnalysisError(
            "not enough samples after preparing FFT (%d); need at least 256" % n_dec
        )
    nfft = min(nfft_pref, _prev_pow2(n_dec))
    if nfft < 256:
        raise AnalysisError("not enough samples for FFT (need at least 256)")
    psd_x = _welch_psd(dec["x"], eff_fs, nfft)
    psd_y = _welch_psd(dec["y"], eff_fs, nfft)
    psd_z = _welch_psd(dec["z"], eff_fs, nfft)
    bins = nfft // 2 + 1
    freqs = [k * eff_fs / nfft for k in range(bins)]
    combined = [psd_x[k] + psd_y[k] + psd_z[k] for k in range(bins)]
    return {
        "format": "raw_data",
        "freqs": freqs,
        "psd_x": psd_x,
        "psd_y": psd_y,
        "psd_z": psd_z,
        "combined": combined,
        "accel_per_hz": None,
        "embedded_shapers": [],
        "rows": raw["rows"],
        "sample_rate_hz": round(fs, 2),
        "fft_rate_hz": round(eff_fs, 2),
        "fft_size": nfft,
        "decimation": factor,
    }


# ---------------------------------------------------------------------------
# Spectrum analysis: peaks, shaper candidates, comparison, text, SVG
# ---------------------------------------------------------------------------


def find_peaks(freqs: Sequence[float], psd: Sequence[float], min_freq: float,
               max_freq: float, max_peaks: int = 5, min_rel: float = 0.06,
               min_sep_hz: float = 2.0) -> List[Dict[str, float]]:
    idxs = [
        i for i, f in enumerate(freqs)
        if min_freq <= f <= max_freq and i < len(psd) and math.isfinite(psd[i])
    ]
    if not idxs:
        raise AnalysisError(
            "no spectrum bins between %.1f and %.1f Hz" % (min_freq, max_freq)
        )
    vmax = max(psd[i] for i in idxs)
    if vmax <= 0.0:
        raise AnalysisError(
            "spectrum is zero between %.1f and %.1f Hz" % (min_freq, max_freq)
        )
    candidates: List[int] = []
    for pos, i in enumerate(idxs):
        val = psd[i]
        left = psd[idxs[pos - 1]] if pos > 0 else None
        right = psd[idxs[pos + 1]] if pos + 1 < len(idxs) else None
        if left is not None and val < left:
            continue
        if right is not None and val <= right:
            continue
        if left is None and right is not None and val <= right:
            continue
        candidates.append(i)
    if not candidates:
        candidates = [max(idxs, key=lambda i: psd[i])]

    refined: List[Dict[str, float]] = []
    for i in candidates:
        freq = freqs[i]
        amp = psd[i]
        if 0 < i < len(psd) - 1 and psd[i - 1] > 0 and psd[i] > 0 and psd[i + 1] > 0:
            y0 = math.log(psd[i - 1])
            y1 = math.log(psd[i])
            y2 = math.log(psd[i + 1])
            denom = y0 - 2.0 * y1 + y2
            if denom < 0.0:
                delta = 0.5 * (y0 - y2) / denom
                if -0.5 <= delta <= 0.5:
                    left_d = freqs[i] - freqs[i - 1]
                    right_d = freqs[i + 1] - freqs[i]
                    step = (left_d + right_d) * 0.5
                    freq = freqs[i] + delta * step
                    amp = math.exp(y1 - 0.25 * (y0 - y2) * delta)
        refined.append({"freq_hz": float(freq), "psd": float(amp)})
    refined.sort(key=lambda item: item["psd"], reverse=True)
    refined_max = max(item["psd"] for item in refined)
    if refined_max <= 0.0:
        refined_max = vmax
    selected: List[Dict[str, float]] = []
    for item in refined:
        if item["psd"] < min_rel * refined_max:
            continue
        if any(abs(item["freq_hz"] - other["freq_hz"]) < min_sep_hz for other in selected):
            continue
        selected.append(item)
        if len(selected) >= max_peaks:
            break
    if not selected:
        selected = [refined[0]]
    for item in selected:
        item["rel"] = min(1.0, item["psd"] / refined_max)
    return selected


def shaper_candidates(primary_hz: float) -> Dict[str, float]:
    out: Dict[str, float] = {}
    for name, ratio in SHAPER_RATIOS:
        out[name] = round(primary_hz * ratio, 1)
    return out


def _analyze_spectrum(spectrum: Dict[str, Any], min_freq: float,
                      max_freq: float) -> Dict[str, Any]:
    freqs = spectrum["freqs"]
    combined = spectrum["combined"]
    peaks = find_peaks(freqs, combined, min_freq, max_freq)
    top = peaks[0]
    strong = [p for p in peaks if p["rel"] >= 0.35]
    primary = min(strong, key=lambda p: p["freq_hz"]) if strong else top
    primary_hz = primary["freq_hz"]
    band_idxs = [i for i, f in enumerate(freqs) if min_freq <= f <= max_freq]
    band_total = sum(combined[i] for i in band_idxs)
    return {
        "dominant_hz": round(top["freq_hz"], 2),
        "dominant_psd": top["psd"],
        "primary_hz": round(primary_hz, 2),
        "peaks": [
            {
                "freq_hz": round(p["freq_hz"], 2),
                "rel": round(p["rel"], 4),
                "psd": p["psd"],
            }
            for p in peaks
        ],
        "shaper_candidates": shaper_candidates(primary_hz),
        "embedded_shapers": list(spectrum.get("embedded_shapers") or []),
        "band_energy": band_total,
        "band_bins": len(band_idxs),
    }


def _resample(freqs: Sequence[float], values: Sequence[float],
              grid: Sequence[float]) -> List[float]:
    out: List[float] = []
    pos = 0
    n = len(freqs)
    for g in grid:
        while pos + 1 < n and freqs[pos + 1] < g:
            pos += 1
        if g <= freqs[0]:
            out.append(max(0.0, float(values[0])))
            continue
        if g >= freqs[-1]:
            out.append(max(0.0, float(values[-1])))
            continue
        while pos + 1 < n and freqs[pos + 1] < g:
            pos += 1
        f0 = freqs[pos]
        f1 = freqs[pos + 1] if pos + 1 < n else f0
        if f1 <= f0:
            out.append(max(0.0, float(values[pos])))
            continue
        t = (g - f0) / (f1 - f0)
        val = values[pos] * (1.0 - t) + values[pos + 1] * t
        out.append(max(0.0, float(val)))
    return out


def compare_spectra(spectrum_a: Dict[str, Any], label_a: str,
                    spectrum_b: Dict[str, Any], label_b: str,
                    min_freq: float, max_freq: float,
                    peaks_a: Optional[Dict[str, Any]] = None,
                    peaks_b: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    fa = spectrum_a["freqs"]
    fb = spectrum_b["freqs"]
    lo = max(min_freq, fa[0], fb[0])
    hi = min(max_freq, fa[-1], fb[-1])
    if hi <= lo + 1.0:
        raise AnalysisError(
            "spectra of %s and %s do not overlap enough to compare" % (label_a, label_b)
        )
    step = 0.5
    count = int((hi - lo) / step) + 1
    grid = [lo + i * step for i in range(count)]
    va = _resample(fa, spectrum_a["combined"], grid)
    vb = _resample(fb, spectrum_b["combined"], grid)
    max_a = max(va) if va else 0.0
    max_b = max(vb) if vb else 0.0
    if max_a <= 0.0 or max_b <= 0.0:
        raise AnalysisError("cannot compare an empty spectrum")
    na = [v / max_a for v in va]
    nb = [v / max_b for v in vb]
    dot = sum(x * y for x, y in zip(na, nb))
    norm_a = math.sqrt(sum(x * x for x in na))
    norm_b = math.sqrt(sum(y * y for y in nb))
    cosine = dot / (norm_a * norm_b) if norm_a > 0 and norm_b > 0 else 0.0
    # Shape correlation on a log scale, clipped 40 dB below each peak.
    la = [math.log10(max(x, 1e-4)) for x in na]
    lb = [math.log10(max(y, 1e-4)) for y in nb]
    mean_a = sum(la) / len(la)
    mean_b = sum(lb) / len(lb)
    cov = sum((x - mean_a) * (y - mean_b) for x, y in zip(la, lb))
    var_a = sum((x - mean_a) ** 2 for x in la)
    var_b = sum((y - mean_b) ** 2 for y in lb)
    shape_corr = cov / math.sqrt(var_a * var_b) if var_a > 0 and var_b > 0 else 0.0
    pa = peaks_a or _analyze_spectrum(spectrum_a, min_freq, max_freq)
    pb = peaks_b or _analyze_spectrum(spectrum_b, min_freq, max_freq)
    f_a = float(pa["dominant_hz"])
    f_b = float(pb["dominant_hz"])
    peak_ratio = f_a / f_b if f_b > 0 else 0.0
    delta_pct = (f_a - f_b) / f_b * 100.0 if f_b > 0 else 0.0
    energy_a = sum(va)
    energy_b = sum(vb)
    energy_ratio = energy_a / energy_b if energy_b > 0 else 0.0
    if 0.85 <= peak_ratio <= 1.18 and (cosine >= 0.45 or shape_corr >= 0.55):
        verdict = (
            "peak frequencies within %.0f%% and spectra similar: axes/belts look balanced"
            % (abs(delta_pct),)
        )
        similar = True
    elif peak_ratio < 0.85 or peak_ratio > 1.18:
        lower = label_a if f_a < f_b else label_b
        verdict = (
            "dominant peaks differ by %.0f%% (%s is lower): check belt tension, "
            "idler pulleys and mechanics on %s" % (abs(delta_pct), lower, lower)
        )
        similar = False
    else:
        verdict = "peaks are close but spectral shapes differ: check belts and mechanics"
        similar = False
    return {
        "pair": [label_a, label_b],
        "band_hz": [round(lo, 2), round(hi, 2)],
        "dominant_hz": [round(f_a, 2), round(f_b, 2)],
        "peak_ratio": round(peak_ratio, 4),
        "peak_delta_pct": round(delta_pct, 2),
        "similarity": round(cosine, 4),
        "shape_correlation": round(shape_corr, 4),
        "energy_ratio": round(energy_ratio, 4),
        "similar": similar,
        "verdict": verdict,
    }


def _average_spectra(spectra: Sequence[Dict[str, Any]], min_freq: float,
                     max_freq: float) -> Dict[str, Any]:
    if len(spectra) == 1:
        return spectra[0]
    lo = max([min_freq] + [s["freqs"][0] for s in spectra])
    hi = min([max_freq] + [s["freqs"][-1] for s in spectra])
    # Prefer the first file's grid inside the overlap (identical Klipper grids).
    first = spectra[0]
    grid = [f for f in first["freqs"] if lo <= f <= hi]
    if len(grid) < 4:
        raise AnalysisError("files of one axis have no common frequency range")
    averaged: Dict[str, Any] = {
        "format": spectra[0]["format"],
        "freqs": grid,
        "psd_x": [0.0] * len(grid),
        "psd_y": [0.0] * len(grid),
        "psd_z": [0.0] * len(grid),
        "combined": [0.0] * len(grid),
        "accel_per_hz": spectra[0].get("accel_per_hz"),
        "embedded_shapers": [],
        "rows": len(grid),
    }
    count = float(len(spectra))
    for spec in spectra:
        for axis in ("psd_x", "psd_y", "psd_z", "combined"):
            res = _resample(spec["freqs"], spec[axis], grid)
            target = averaged[axis]
            for i, val in enumerate(res):
                target[i] += val / count
    return averaged


def analyze_files(items: Sequence[Any], min_freq: float = DEFAULT_MIN_FREQ,
                  max_freq: float = DEFAULT_MAX_FREQ) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """Analyse resonance CSV files.

    items: sequence of file paths, or (label, path) pairs.  Several files with
    the same label/axis are averaged.  Returns (result, plot_data); result is
    JSON-serialisable, plot_data holds spectra used for the SVG graph.
    """
    if not items:
        raise AnalysisError("no CSV files given")
    if min_freq < 0.0 or max_freq <= min_freq:
        raise AnalysisError("invalid analysis band %.1f-%.1f Hz" % (min_freq, max_freq))
    normalised: List[Tuple[str, str]] = []
    for item in items:
        if isinstance(item, (tuple, list)) and len(item) == 2:
            label, path = str(item[0]), str(item[1])
        else:
            path = str(item)
            label = detect_axis(path)
        normalised.append((label, path))

    file_entries: List[Dict[str, Any]] = []
    grouped: Dict[str, List[Tuple[int, Dict[str, Any]]]] = {}
    order: List[str] = []
    for idx, (label, path) in enumerate(normalised):
        raw = parse_resonance_csv(path)
        if raw["format"] == "raw_data":
            spec = raw_to_spectrum(raw)
            extra = {
                "sample_rate_hz": spec.get("sample_rate_hz"),
                "fft_rate_hz": spec.get("fft_rate_hz"),
                "fft_size": spec.get("fft_size"),
                "decimation": spec.get("decimation"),
            }
        else:
            spec = raw
            extra = {}
        probe = _analyze_spectrum(spec, min_freq, max_freq)
        entry = {
            "file": os.path.basename(path),
            "axis": label,
            "format": spec["format"],
            "rows": spec["rows"],
        }
        if spec.get("accel_per_hz") is not None:
            entry["accel_per_hz"] = round(float(spec["accel_per_hz"]), 2)
        entry.update(extra)
        entry["dominant_hz"] = probe["dominant_hz"]
        entry["primary_hz"] = probe["primary_hz"]
        entry["peaks"] = probe["peaks"]
        entry["shaper_candidates"] = probe["shaper_candidates"]
        entry["embedded_shapers"] = probe["embedded_shapers"]
        file_entries.append(entry)
        key = label
        if key not in grouped:
            grouped[key] = []
            order.append(key)
        grouped[key].append((idx, spec))

    groups: List[Dict[str, Any]] = []
    group_spectra: Dict[str, Dict[str, Any]] = {}
    for key in order:
        members = grouped[key]
        spectra = [spec for _, spec in members]
        avg = _average_spectra(spectra, min_freq, max_freq)
        probe = _analyze_spectrum(avg, min_freq, max_freq)
        embedded: List[str] = []
        for spec in spectra:
            for name in spec.get("embedded_shapers") or []:
                if name not in embedded:
                    embedded.append(name)
        group_spectra[key] = avg
        groups.append({
            "axis": key,
            "files": [file_entries[idx]["file"] for idx, _ in members],
            "format": avg["format"],
            "dominant_hz": probe["dominant_hz"],
            "primary_hz": probe["primary_hz"],
            "peaks": probe["peaks"],
            "shaper_candidates": probe["shaper_candidates"],
            "embedded_shapers": embedded,
        })

    comparison: Optional[Dict[str, Any]] = None
    if len(groups) >= 2:
        first_key, second_key = order[0], order[1]
        if "X" in group_spectra and "Y" in group_spectra:
            first_key, second_key = "X", "Y"
        first_group = next(g for g in groups if g["axis"] == first_key)
        second_group = next(g for g in groups if g["axis"] == second_key)
        try:
            comparison = compare_spectra(
                group_spectra[first_key], first_key,
                group_spectra[second_key], second_key,
                min_freq, max_freq, first_group, second_group,
            )
        except AnalysisError:
            comparison = None

    result: Dict[str, Any] = {
        "version": VERSION,
        "generated_utc": utc_now_iso(),
        "stamp": time.strftime("%Y%m%d_%H%M%S", time.gmtime()),
        "band_hz": [round(min_freq, 2), round(max_freq, 2)],
        "files": file_entries,
        "groups": groups,
        "comparison": comparison,
    }
    result["text"] = format_analysis_text(result)
    return result, {"spectra": group_spectra, "band_hz": result["band_hz"]}


def format_analysis_text(result: Dict[str, Any]) -> str:
    band = result.get("band_hz") or [DEFAULT_MIN_FREQ, DEFAULT_MAX_FREQ]
    lines: List[str] = []
    lines.append(
        "Datel OS vibration analysis (band %.1f-%.1f Hz, %s)"
        % (band[0], band[1], result.get("generated_utc", ""))
    )
    for group in result.get("groups", []):
        axis = group["axis"]
        peaks = group.get("peaks") or []
        if peaks:
            peak_txt = ", ".join(
                "%.1f Hz (%.0f%%)" % (p["freq_hz"], p["rel"] * 100.0) for p in peaks[:4]
            )
        else:
            peak_txt = "none"
        files = group.get("files") or []
        extra = ""
        if len(files) > 1:
            extra = " [average of %d files]" % len(files)
        lines.append(
            "%s: dominant peak %.1f Hz; peaks: %s%s"
            % (axis, group["dominant_hz"], peak_txt, extra)
        )
        cand = group.get("shaper_candidates") or {}
        if cand:
            cand_txt = ", ".join(
                "%s %.1f" % (name, cand[name]) for name, _ in SHAPER_RATIOS if name in cand
            )
            lines.append(
                "   rough shaper freqs from %.1f Hz: %s Hz"
                % (group["primary_hz"], cand_txt)
            )
        if group.get("embedded_shapers"):
            lines.append(
                "   fitted shaper columns in CSV: %s"
                % ", ".join(group["embedded_shapers"])
            )
    comparison = result.get("comparison")
    if comparison:
        lines.append(
            "%s vs %s: dominant %.1f / %.1f Hz (ratio %.2f, %+.0f%%); "
            "similarity %.2f, shape correlation %.2f; %s"
            % (
                comparison["pair"][0], comparison["pair"][1],
                comparison["dominant_hz"][0], comparison["dominant_hz"][1],
                comparison["peak_ratio"], comparison["peak_delta_pct"],
                comparison["similarity"], comparison["shape_correlation"],
                comparison["verdict"],
            )
        )
    elif len(result.get("groups", [])) == 1:
        lines.append(
            "Only one axis in this analysis; pass both X and Y files "
            "(k1os-diag analyze x.csv y.csv) to compare them."
        )
    lines.append(
        "Note: shaper frequencies are rough candidates from the main peak; "
        "SHAPER_CALIBRATE fits the real residual vibrations. Save fitted "
        "values with SAVE_CONFIG."
    )
    return "\n".join(lines) + "\n"


_PLOT_COLORS = ["#1f77b4", "#d62728", "#2ca02c", "#9467bd", "#ff7f0e", "#17becf"]


def render_svg(plot_data: Dict[str, Any], result: Dict[str, Any],
               width: int = 920, height: int = 540) -> str:
    """Render the PSD spectra as a self-contained SVG graph (dB, normalised)."""
    spectra: Dict[str, Dict[str, Any]] = plot_data.get("spectra") or {}
    band = plot_data.get("band_hz") or result.get("band_hz") or [DEFAULT_MIN_FREQ, DEFAULT_MAX_FREQ]
    fmin, fmax = float(band[0]), float(band[1])
    if fmax <= fmin:
        fmax = fmin + 1.0
    # Global peak to normalise the dB scale.
    global_max = 0.0
    for spec in spectra.values():
        freqs = spec["freqs"]
        combined = spec["combined"]
        for f, v in zip(freqs, combined):
            if fmin <= f <= fmax and v > global_max:
                global_max = v
    if global_max <= 0.0:
        global_max = 1.0
    left, right, top, bottom = 72, 28, 54, 58
    plot_w = width - left - right
    plot_h = height - top - bottom
    db_floor = -40.0
    max_points = 700

    def x_px(freq: float) -> float:
        return left + (freq - fmin) / (fmax - fmin) * plot_w

    def y_px(db: float) -> float:
        db_clamped = max(db_floor, min(0.0, db))
        return top + (0.0 - db_clamped) / (0.0 - db_floor) * plot_h

    out: List[str] = []
    out.append('<?xml version="1.0" encoding="UTF-8"?>')
    out.append(
        '<svg xmlns="http://www.w3.org/2000/svg" width="%d" height="%d" '
        'viewBox="0 0 %d %d" font-family="DejaVu Sans, Arial, sans-serif" '
        'font-size="12">' % (width, height, width, height)
    )
    out.append("<title>Datel OS resonance spectrum</title>")
    out.append('<rect x="0" y="0" width="%d" height="%d" fill="#ffffff"/>' % (width, height))
    title = "Datel OS resonance spectrum (%s)" % ", ".join(
        "%s %.1f Hz" % (g["axis"], g["dominant_hz"]) for g in result.get("groups", [])
    )
    out.append(
        '<text x="%d" y="28" font-size="17" font-weight="bold" fill="#111111">%s</text>'
        % (left, _xml_escape(title))
    )
    out.append(
        '<text x="%d" y="45" font-size="11" fill="#555555">%s - PSD in dB relative to the '
        'highest peak (-40 dB floor); dashed lines mark dominant peaks</text>'
        % (left, _xml_escape(result.get("generated_utc", "")))
    )
    # Plot background and grid.
    out.append(
        '<rect x="%d" y="%d" width="%d" height="%d" fill="#fbfbfd" stroke="#cccccc"/>'
        % (left, top, plot_w, plot_h)
    )
    for db in (0, -10, -20, -30, -40):
        y = y_px(float(db))
        out.append(
            '<line x1="%d" y1="%.1f" x2="%d" y2="%.1f" stroke="#e3e3e8" stroke-width="1"/>'
            % (left, y, left + plot_w, y)
        )
        out.append(
            '<text x="%d" y="%.1f" text-anchor="end" font-size="11" fill="#444444">%d dB</text>'
            % (left - 8, y + 4.0, db)
        )
    # X ticks at sensible intervals.
    span = fmax - fmin
    if span <= 30:
        tick_step = 5.0
    elif span <= 80:
        tick_step = 10.0
    elif span <= 180:
        tick_step = 20.0
    else:
        tick_step = 50.0
    tick = math.ceil(fmin / tick_step) * tick_step
    while tick <= fmax + 1e-6:
        x = x_px(tick)
        out.append(
            '<line x1="%.1f" y1="%d" x2="%.1f" y2="%d" stroke="#e3e3e8" stroke-width="1"/>'
            % (x, top, x, top + plot_h)
        )
        out.append(
            '<text x="%.1f" y="%d" text-anchor="middle" font-size="11" fill="#444444">%.0f</text>'
            % (x, top + plot_h + 18, tick)
        )
        tick += tick_step
    out.append(
        '<text x="%.1f" y="%d" text-anchor="middle" font-size="13" fill="#222222">Frequency (Hz)</text>'
        % (left + plot_w / 2.0, height - 16)
    )
    out.append(
        '<text x="18" y="%.1f" text-anchor="middle" font-size="13" fill="#222222" '
        'transform="rotate(-90 18 %.1f)">PSD (dB, normalised)</text>'
        % (top + plot_h / 2.0, top + plot_h / 2.0)
    )
    # Spectra polylines.
    legend_x = left + 12
    legend_y = top + 18
    for idx, (axis, spec) in enumerate(spectra.items()):
        color = _PLOT_COLORS[idx % len(_PLOT_COLORS)]
        freqs = spec["freqs"]
        combined = spec["combined"]
        pts: List[Tuple[float, float]] = []
        for f, val in zip(freqs, combined):
            if f < fmin - 1e-9 or f > fmax + 1e-9:
                continue
            ratio = val / global_max
            db = 10.0 * math.log10(ratio) if ratio > 1e-12 else -120.0
            if db < db_floor:
                db = db_floor
            pts.append((x_px(f), y_px(db)))
        if not pts:
            continue
        stride = max(1, len(pts) // max_points)
        if stride > 1:
            sampled = pts[::stride]
            if sampled[-1] != pts[-1]:
                sampled.append(pts[-1])
        else:
            sampled = pts
        poly = " ".join("%.1f,%.1f" % (x, y) for x, y in sampled)
        out.append(
            '<polyline fill="none" stroke="%s" stroke-width="1.8" '
            'stroke-linejoin="round" points="%s"/>' % (color, poly)
        )
        # Legend entry.
        ly = legend_y + idx * 18
        out.append(
            '<line x1="%d" y1="%d" x2="%d" y2="%d" stroke="%s" stroke-width="3"/>'
            % (legend_x, ly, legend_x + 22, ly, color)
        )
        out.append(
            '<text x="%d" y="%d" font-size="12" fill="#222222">%s</text>'
            % (legend_x + 28, ly + 4, _xml_escape(axis))
        )
        # Dominant peak marker.
        group = next((g for g in result.get("groups", []) if g["axis"] == axis), None)
        if group:
            peak_x = x_px(float(group["dominant_hz"]))
            out.append(
                '<line x1="%.1f" y1="%d" x2="%.1f" y2="%d" stroke="%s" stroke-width="1" '
                'stroke-dasharray="5,4" opacity="0.8"/>'
                % (peak_x, top, peak_x, top + plot_h, color)
            )
            label_y = top + 26 + idx * 16
            out.append(
                '<text x="%.1f" y="%d" font-size="11" fill="%s">%.1f Hz</text>'
                % (peak_x + 4, label_y, color, group["dominant_hz"])
            )
    out.append(
        '<text x="%d" y="%d" font-size="10" fill="#777777">generated by k1os-diag (zklippy '
        'compatible, stdlib only)</text>' % (left, height - 4)
    )
    out.append("</svg>")
    return "\n".join(out) + "\n"


def write_report(result: Dict[str, Any], plot_data: Dict[str, Any],
                 output_dir: str, label: str = "resonance") -> Dict[str, str]:
    """Write <label>_<stamp>.{txt,json,svg} and <label>_latest.* into output_dir."""
    os.makedirs(output_dir, exist_ok=True)
    safe_label = re.sub(r"[^A-Za-z0-9_-]+", "_", label).strip("_") or "resonance"
    stamp = result.get("stamp") or time.strftime("%Y%m%d_%H%M%S", time.gmtime())
    text = result.get("text") or format_analysis_text(result)
    svg = render_svg(plot_data, result)
    artifacts: Dict[str, str] = {}
    for key, prefix in (("dated", "%s_%s" % (safe_label, stamp)),
                        ("latest", "%s_latest" % safe_label)):
        for ext in ("txt", "json", "svg"):
            artifacts["%s_%s" % (ext, key)] = os.path.join(
                output_dir, "%s.%s" % (prefix, ext))
    json_result = dict(result)
    json_result["artifacts"] = artifacts
    json_text = json.dumps(json_result, indent=2, sort_keys=True) + "\n"
    contents = {"txt": text, "json": json_text, "svg": svg}
    for key in ("dated", "latest"):
        for ext in ("txt", "json", "svg"):
            with open(artifacts["%s_%s" % (ext, key)], "w", encoding="utf-8") as handle:
                handle.write(contents[ext])
    return artifacts


def read_latest_report(output_dir: str, label: str = "resonance") -> Optional[Dict[str, Any]]:
    path = os.path.join(output_dir, "%s_latest.json" % label)
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


# ---------------------------------------------------------------------------
# Bed mesh analysis (replaces BED_MESH_CHECK)
# ---------------------------------------------------------------------------


def _matrix_points(matrix: Any) -> Optional[List[List[Optional[float]]]]:
    if not isinstance(matrix, (list, tuple)) or not matrix:
        return None
    rows: List[List[Optional[float]]] = []
    for row in matrix:
        if not isinstance(row, (list, tuple)):
            return None
        vals: List[Optional[float]] = []
        for cell in row:
            if cell is None:
                vals.append(None)
            elif isinstance(cell, bool):
                return None
            else:
                try:
                    v = float(cell)
                except (TypeError, ValueError):
                    return None
                vals.append(v if math.isfinite(v) else None)
        rows.append(vals)
    if not rows or not rows[0]:
        return None
    width = len(rows[0])
    if any(len(row) != width for row in rows):
        return None
    if all(v is None for row in rows for v in row):
        return None
    return rows


def _flatten_points(rows: Sequence[Sequence[Optional[float]]]) -> List[float]:
    return [v for row in rows for v in row if v is not None]


def _max_abs_diff(a: Sequence[Sequence[Optional[float]]],
                  b: Sequence[Sequence[Optional[float]]]) -> Optional[float]:
    if len(a) != len(b):
        return None
    best = 0.0
    for ra, rb in zip(a, b):
        if len(ra) != len(rb):
            return None
        for va, vb in zip(ra, rb):
            if va is None or vb is None:
                continue
            diff = abs(va - vb)
            if diff > best:
                best = diff
    return best


def _saved_mesh_view(bed_mesh: Any) -> Tuple[Optional[str], Optional[Dict[str, Any]]]:
    """Build an active-mesh-shaped view from a saved profile, if one exists.

    zklippy reports no active mesh at standby while the saved profiles remain
    in bed_mesh.profiles; this lets the status summary show the saved default
    instead of warning that a healthy idle printer has no mesh.
    """
    if not isinstance(bed_mesh, dict):
        return None, None
    profiles = bed_mesh.get("profiles")
    if not isinstance(profiles, dict) or not profiles:
        return None, None
    current = str(bed_mesh.get("profile_name") or "")
    name = current if current in profiles else (
        "default" if "default" in profiles else sorted(profiles)[0])
    entry = profiles.get(name)
    if not isinstance(entry, dict):
        return None, None
    points = entry.get("points")
    if isinstance(points, str):
        rows: List[List[float]] = []
        for line in points.splitlines():
            vals = []
            for token in line.replace(";", ",").split(","):
                token = token.strip()
                if not token:
                    continue
                try:
                    vals.append(float(token))
                except ValueError:
                    vals = []
                    break
            if vals:
                rows.append(vals)
        points = rows
    matrix = _matrix_points(points)
    if matrix is None:
        return None, None
    params = entry.get("mesh_params") if isinstance(entry.get("mesh_params"), dict) else {}
    view: Dict[str, Any] = {
        "profile_name": name,
        "profiles": profiles,
        "probed_matrix": matrix,
    }
    for axis in ("x", "y"):
        lo = _as_float(params.get("min_" + axis))
        hi = _as_float(params.get("max_" + axis))
        if lo is not None and hi is not None:
            view["mesh_min"] = [view.get("mesh_min", [0.0, 0.0])[0],
                                view.get("mesh_min", [0.0, 0.0])[1]]
            view["mesh_max"] = [view.get("mesh_max", [0.0, 0.0])[0],
                                view.get("mesh_max", [0.0, 0.0])[1]]
            if axis == "x":
                view["mesh_min"][0] = lo
                view["mesh_max"][0] = hi
            else:
                view["mesh_min"][1] = lo
                view["mesh_max"][1] = hi
    return name, view


def analyze_mesh(bed_mesh: Any, thresholds: Optional[Dict[str, Any]] = None,
                 axis_limits: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Analyse a Klipper bed_mesh object status (as returned by objects/query).

    probed_matrix is indexed [y][x] in Klipper/Kalico: rows are Y, columns X.
    """
    th = dict(MESH_DEFAULTS)
    if thresholds:
        for key in th:
            val = _as_float(thresholds.get(key))
            if val is not None and val > 0.0:
                th[key] = val
    result: Dict[str, Any] = {
        "available": False,
        "status": "no_mesh",
        "profile_name": "",
        "profiles": [],
        "mesh_min": None,
        "mesh_max": None,
        "source": None,
        "rows": 0,
        "cols": 0,
        "points": 0,
        "min": None,
        "max": None,
        "mean": None,
        "range": None,
        "variance": None,
        "stdev": None,
        "max_deviation": None,
        "max_deviation_at": None,
        "max_adjacent_delta": None,
        "max_adjacent_at": None,
        "high_spots": [],
        "low_spots": [],
        "profile_match": None,
        "thresholds": th,
        "warnings": [],
        "advice": [],
    }
    if not isinstance(bed_mesh, dict) or not bed_mesh:
        result["warnings"].append("bed_mesh is not configured or Klipper is not ready")
        result["advice"].append(
            "Bed mesh support is missing; check [bed_mesh] in the Klipper configuration."
        )
        result["text"] = format_mesh_text(result)
        return result

    profile_name = bed_mesh.get("profile_name") or ""
    profiles_raw = bed_mesh.get("profiles")
    profiles: List[str] = []
    profile_map: Dict[str, Any] = {}
    if isinstance(profiles_raw, dict):
        profiles = sorted(str(k) for k in profiles_raw.keys())
        profile_map = profiles_raw
    elif isinstance(profiles_raw, (list, tuple)):
        profiles = sorted(str(p) for p in profiles_raw)
    result["profile_name"] = str(profile_name)
    result["profiles"] = profiles

    mesh_min = bed_mesh.get("mesh_min")
    mesh_max = bed_mesh.get("mesh_max")
    if (isinstance(mesh_min, (list, tuple)) and len(mesh_min) >= 2 and
            _as_float(mesh_min[0]) is not None and _as_float(mesh_min[1]) is not None):
        result["mesh_min"] = [round(float(mesh_min[0]), 3), round(float(mesh_min[1]), 3)]
    if (isinstance(mesh_max, (list, tuple)) and len(mesh_max) >= 2 and
            _as_float(mesh_max[0]) is not None and _as_float(mesh_max[1]) is not None):
        result["mesh_max"] = [round(float(mesh_max[0]), 3), round(float(mesh_max[1]), 3)]

    probed = _matrix_points(bed_mesh.get("probed_matrix"))
    mesh_mat = _matrix_points(bed_mesh.get("mesh_matrix"))
    source = None
    rows = None
    if probed is not None:
        source, rows = "probed_matrix", probed
    elif mesh_mat is not None:
        source, rows = "mesh_matrix", mesh_mat
    if rows is None:
        result["warnings"].append("No bed mesh is active (the bed has not been probed)")
        if profiles:
            result["warnings"].append(
                "Saved mesh profile(s) exist (%s) but none is loaded" % ", ".join(profiles)
            )
            result["advice"].append(
                "Load one with BED_MESH_PROFILE LOAD=%s or probe a fresh mesh with "
                "CX_PRINT_LEVELING_CALIBRATION" % (profile_name or profiles[0])
            )
        else:
            result["advice"].append(
                "Run CX_PRINT_LEVELING_CALIBRATION (or G28 then BED_MESH_CALIBRATE) "
                "to create a mesh before printing."
            )
        result["text"] = format_mesh_text(result)
        return result

    result["available"] = True
    result["source"] = source
    result["rows"] = len(rows)
    result["cols"] = len(rows[0])
    flat = _flatten_points(rows)
    if not flat:
        result["available"] = False
        result["warnings"].append("Active bed mesh contains no numeric points")
        result["text"] = format_mesh_text(result)
        return result
    count = len(flat)
    z_min = min(flat)
    z_max = max(flat)
    mean = sum(flat) / count
    variance = sum((v - mean) ** 2 for v in flat) / count
    result.update({
        "points": count,
        "min": z_min,
        "max": z_max,
        "mean": mean,
        "range": z_max - z_min,
        "variance": variance,
        "stdev": math.sqrt(variance),
    })

    # Coordinates for each probed point (Klipper matrix rows are Y).
    def coord(row_idx: int, col_idx: int) -> Tuple[Optional[float], Optional[float]]:
        if result["mesh_min"] is None or result["mesh_max"] is None:
            return None, None
        x0, y0 = result["mesh_min"]
        x1, y1 = result["mesh_max"]
        nx = result["cols"]
        ny = result["rows"]
        x = x0 + (x1 - x0) * (col_idx / float(nx - 1)) if nx > 1 else x0
        y = y0 + (y1 - y0) * (row_idx / float(ny - 1)) if ny > 1 else y0
        return round(x, 2), round(y, 2)

    spot_threshold = th["spot_threshold"]
    high_spots: List[Dict[str, Any]] = []
    low_spots: List[Dict[str, Any]] = []
    max_dev = 0.0
    max_dev_at: Optional[Dict[str, Any]] = None
    for r_idx, row in enumerate(rows):
        for c_idx, val in enumerate(row):
            if val is None:
                continue
            delta = val - mean
            x, y = coord(r_idx, c_idx)
            info = {
                "x": x, "y": y, "z": round(val, 4),
                "delta": round(delta, 4), "row": r_idx, "col": c_idx,
            }
            if abs(delta) > abs(max_dev):
                max_dev = delta
                max_dev_at = info
            if delta >= spot_threshold:
                high_spots.append(info)
            elif -delta >= spot_threshold:
                low_spots.append(info)
    high_spots.sort(key=lambda item: (-item["delta"], item["row"], item["col"]))
    low_spots.sort(key=lambda item: (item["delta"], item["row"], item["col"]))
    result["high_spots"] = high_spots
    result["low_spots"] = low_spots
    if max_dev_at is not None:
        result["max_deviation"] = max_dev_at["delta"]
        result["max_deviation_at"] = max_dev_at

    # Largest step between neighbouring probed points.
    max_adj = 0.0
    max_adj_at: Optional[Dict[str, Any]] = None
    for r_idx in range(result["rows"]):
        for c_idx in range(result["cols"]):
            here = rows[r_idx][c_idx]
            if here is None:
                continue
            for dr, dc in ((0, 1), (1, 0)):
                rr, cc = r_idx + dr, c_idx + dc
                if rr >= result["rows"] or cc >= result["cols"]:
                    continue
                there = rows[rr][cc]
                if there is None:
                    continue
                diff = abs(there - here)
                if diff > max_adj:
                    max_adj = diff
                    x1, y1 = coord(r_idx, c_idx)
                    x2, y2 = coord(rr, cc)
                    max_adj_at = {
                        "delta": round(diff, 4),
                        "from": [x1, y1],
                        "to": [x2, y2],
                        "from_z": round(here, 4),
                        "to_z": round(there, 4),
                    }
    result["max_adjacent_delta"] = round(max_adj, 4)
    result["max_adjacent_at"] = max_adj_at

    warnings: List[str] = result["warnings"]
    advice: List[str] = result["advice"]
    if result["range"] >= th["warn_range"]:
        warnings.append(
            "Mesh range %.3f mm is at or above %.2f mm: the bed is uneven"
            % (result["range"], th["warn_range"])
        )
        advice.append(
            "Check the bed screws/gantry and remove debris under the sheet; "
            "then re-probe with CX_PRINT_LEVELING_CALIBRATION"
        )
    if max_dev_at is not None and abs(max_dev) >= th["warn_deviation"]:
        where = ""
        if max_dev_at["x"] is not None:
            where = " at X=%.1f Y=%.1f" % (max_dev_at["x"], max_dev_at["y"])
        warnings.append(
            "A probed point deviates %+.3f mm from the mesh mean%s"
            % (max_dev, where)
        )
    if max_adj >= th["adjacent_threshold"] and max_adj_at is not None:
        fr = max_adj_at["from"]
        to = max_adj_at["to"]
        where = ""
        if fr[0] is not None:
            where = " between (%.1f, %.1f) and (%.1f, %.1f)" % (fr[0], fr[1], to[0], to[1])
        warnings.append(
            "Neighbouring probed points differ by %.3f mm%s: possible debris, "
            "sheet lift or probe noise" % (max_adj, where)
        )

    # Profile / staleness checks.
    if profile_name:
        if profile_map and profile_name in profile_map and isinstance(profile_map[profile_name], dict):
            saved_points = _matrix_points(profile_map[profile_name].get("points"))
            if saved_points is not None and probed is not None:
                diff = _max_abs_diff(saved_points, probed)
                if diff is None:
                    result["profile_match"] = False
                    warnings.append(
                        "Active mesh shape differs from saved profile [%s] "
                        "(adaptive mesh or different probe area?)" % profile_name
                    )
                elif diff > 0.0005:
                    result["profile_match"] = False
                    warnings.append(
                        "Active mesh differs from saved profile [%s] by up to %.4f mm "
                        "(adaptive mesh or unsaved change?)" % (profile_name, diff)
                    )
                else:
                    result["profile_match"] = True
        elif profiles and profile_name not in profiles:
            result["profile_match"] = False
            warnings.append(
                "Active profile [%s] is not in the saved profiles (%s)"
                % (profile_name, ", ".join(profiles) or "none")
            )
    else:
        result["profile_match"] = False
        warnings.append(
            "Active mesh has no saved profile name (calibrated but not saved as a profile?)"
        )
        advice.append(
            "Save it with BED_MESH_PROFILE SAVE=default followed by SAVE_CONFIG, or "
            "re-probe with CX_PRINT_LEVELING_CALIBRATION PROFILE=default"
        )
    if profiles and not profile_name:
        advice.append(
            "Saved profile(s) available: %s; load one with BED_MESH_PROFILE LOAD=<name>"
            % ", ".join(profiles)
        )

    # Mesh bounds against travel limits when given.
    if axis_limits:
        mesh_max_lim = axis_limits.get("axis_maximum")
        mesh_min_lim = axis_limits.get("axis_minimum")
        if result["mesh_min"] is not None and result["mesh_max"] is not None:
            x0, y0 = result["mesh_min"]
            x1, y1 = result["mesh_max"]
            try:
                if isinstance(mesh_max_lim, (list, tuple)) and len(mesh_max_lim) >= 2:
                    ax = float(mesh_max_lim[0])
                    ay = float(mesh_max_lim[1])
                    if x1 > ax + 0.5 or y1 > ay + 0.5:
                        warnings.append(
                            "Mesh bounds X %.1f-%.1f Y %.1f-%.1f exceed the axis maximum "
                            "(%.1f, %.1f)" % (x0, x1, y0, y1, ax, ay)
                        )
                if isinstance(mesh_min_lim, (list, tuple)) and len(mesh_min_lim) >= 2:
                    ax = float(mesh_min_lim[0])
                    ay = float(mesh_min_lim[1])
                    if x0 < ax - 0.5 or y0 < ay - 0.5:
                        warnings.append(
                            "Mesh bounds X %.1f-%.1f Y %.1f-%.1f start below the axis "
                            "minimum (%.1f, %.1f)" % (x0, x1, y0, y1, ax, ay)
                        )
            except (TypeError, ValueError):
                pass

    if warnings:
        result["status"] = "warn"
    else:
        result["status"] = "ok"
    if result["status"] == "ok":
        advice.append("Mesh looks usable; no action needed now")
    advice.append(
        "Profile age is not reported by Klipper: re-probe after changing the bed, "
        "sheet, nozzle or probing temperature, or if the first layer drifts"
    )
    result["text"] = format_mesh_text(result)
    return result


def format_mesh_text(mesh: Dict[str, Any]) -> str:
    lines: List[str] = []
    state = str(mesh.get("status", "no_mesh")).upper()
    profile = mesh.get("profile_name") or "(none)"
    profiles = mesh.get("profiles") or []
    prof_txt = ", ".join(profiles) if profiles else "none"
    lines.append(
        "Datel OS bed mesh [%s]: profile \"%s\", saved profiles: %s"
        % (state, profile, prof_txt)
    )
    if not mesh.get("available"):
        for warning in mesh.get("warnings") or []:
            lines.append("  ! " + warning)
        for item in mesh.get("advice") or []:
            lines.append("  > " + item)
        return "\n".join(lines) + "\n"
    bounds = ""
    if mesh.get("mesh_min") and mesh.get("mesh_max"):
        bounds = ", bounds X %.1f-%.1f Y %.1f-%.1f mm" % (
            mesh["mesh_min"][0], mesh["mesh_max"][0],
            mesh["mesh_min"][1], mesh["mesh_max"][1],
        )
    lines.append(
        "Points: %dx%d (%s)%s" % (mesh["cols"], mesh["rows"], mesh["source"], bounds)
    )
    lines.append(
        "Z mm: mean %+.3f, range %.3f (min %+.3f, max %+.3f), variance %.4f, stdev %.3f"
        % (
            mesh["mean"], mesh["range"], mesh["min"], mesh["max"],
            mesh["variance"], mesh["stdev"],
        )
    )
    dev_at = mesh.get("max_deviation_at")
    if dev_at and dev_at.get("x") is not None:
        lines.append(
            "Largest deviation from mean: %+.3f mm at X=%.1f Y=%.1f"
            % (dev_at["delta"], dev_at["x"], dev_at["y"])
        )
    adj_at = mesh.get("max_adjacent_at")
    if adj_at and adj_at.get("from", [None])[0] is not None:
        lines.append(
            "Largest neighbouring step: %.3f mm between (%.1f, %.1f) and (%.1f, %.1f)"
            % (
                adj_at["delta"], adj_at["from"][0], adj_at["from"][1],
                adj_at["to"][0], adj_at["to"][1],
            )
        )
    th = mesh.get("thresholds") or MESH_DEFAULTS

    def spot_text(spots: Sequence[Dict[str, Any]]) -> str:
        shown = [
            "(%s, %s) %+.3f mm" % (
                "%.1f" % s["x"] if s["x"] is not None else "?",
                "%.1f" % s["y"] if s["y"] is not None else "?",
                s["delta"],
            )
            for s in spots[:6]
        ]
        if len(spots) > 6:
            shown.append("... %d more" % (len(spots) - 6))
        return ", ".join(shown)

    lines.append(
        "High spots (>= %.2f mm above mean): %s"
        % (th["spot_threshold"], spot_text(mesh["high_spots"]) or "none")
    )
    lines.append(
        "Low spots (>= %.2f mm below mean): %s"
        % (th["spot_threshold"], spot_text(mesh["low_spots"]) or "none")
    )
    if mesh.get("profile_match") is True:
        lines.append("Active mesh matches saved profile [%s]" % profile)
    elif mesh.get("profile_match") is False:
        lines.append("Active mesh is not verified against a saved profile")
    for warning in mesh.get("warnings") or []:
        lines.append("WARNING: " + warning)
    for item in mesh.get("advice") or []:
        lines.append("Advice: " + item)
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# Printer status summary
# ---------------------------------------------------------------------------

# Fields requested from Moonraker's /printer/objects/query.  Unknown objects
# are returned as {} and unknown fields as null, so this is safe across
# zklippy versions.
STATUS_QUERY: Dict[str, Optional[List[str]]] = {
    "webhooks": ["state", "state_message"],
    "print_stats": ["state", "filename", "print_duration", "message"],
    "idle_timeout": ["state"],
    "toolhead": ["homed_axes", "axis_maximum", "axis_minimum"],
    "mcu": ["mcu_version", "mcu_build_versions", "last_stats", "non_critical_disconnected"],
    "mcu nozzle_mcu": ["mcu_version", "mcu_build_versions", "last_stats", "non_critical_disconnected"],
    "mcu leveling_mcu": ["mcu_version", "mcu_build_versions", "last_stats", "non_critical_disconnected"],
    "temperature_sensor mcu_temp": ["temperature"],
    "temperature_sensor chamber_temp": ["temperature"],
    "heater_bed": ["temperature", "target"],
    "extruder": ["temperature", "target"],
    "tmc2209 stepper_x": ["drv_status", "run_current"],
    "tmc2209 stepper_y": ["drv_status", "run_current"],
    "tmc2209 stepper_z": ["drv_status", "run_current"],
    "tmc2209 extruder": ["drv_status", "run_current"],
    "bed_mesh": ["profile_name", "mesh_min", "mesh_max", "probed_matrix", "mesh_matrix", "profiles"],
    "input_shaper": [
        "shaper_type_x", "shaper_freq_x", "shaper_type_y", "shaper_freq_y",
        "damping_ratio_x", "damping_ratio_y",
    ],
    "adxl345": ["is_active"],
    "probe": ["last_z_result"],
    "load_cell_probe": ["is_calibrated", "counts_per_gram", "trigger_force", "force_safety_limit"],
    # configfile.config lists the configured sections.  adxl345 and
    # resonance_tester have no get_status() in Klipper/Kalico, so they do NOT
    # appear in printer.objects.list; section presence is the reliable check.
    "configfile": ["config"],
}

_TMC_NORMAL = ("cs_actual", "stst")
_TMC_STANDSTILL = ("ola", "olb")
_TMC_ATTENTION = ("ot", "otpw", "s2ga", "s2gb", "s2vsa", "s2vsb", "t120", "t143", "t150", "t157")

_STATUS_CAPABILITIES = (
    "adxl345", "resonance_tester", "bed_mesh", "input_shaper", "load_cell_probe",
    "probe", "phase_correction", "stepper_tone", "axis_twist_compensation",
    "skew_correction", "save_variables", "gcode_shell_command",
)


def config_sections(raw_status: Any) -> set:
    """Lower-cased config section names from configfile.config, if reported."""
    raw = raw_status if isinstance(raw_status, dict) else {}
    cfg = raw.get("configfile") if isinstance(raw.get("configfile"), dict) else {}
    config = cfg.get("config") if isinstance(cfg.get("config"), dict) else {}
    return set(str(key).strip().lower() for key in config.keys())


def has_config_section(sections: Iterable[str], name: str) -> bool:
    name = name.lower()
    return any(sec == name or sec.startswith(name + " ") or sec.startswith(name + ":")
               for sec in sections)


def module_available(raw_status: Any, object_list: Optional[Sequence[str]],
                     section: str) -> bool:
    """Whether a Klipper module/section is configured.

    adxl345, resonance_tester and several extras do not define get_status(), so
    they are absent from printer.objects.list even when configured.  The
    configfile.config sections are authoritative when available; the object
    list is only a fallback for minimal/older status data.
    """
    sections = config_sections(raw_status)
    if sections:
        return has_config_section(sections, section)
    objects = set(str(item).lower() for item in (object_list or []))
    return any(obj == section or obj.startswith(section + " ") for obj in objects)


def adxl_available(raw_status: Any, object_list: Optional[Sequence[str]] = None) -> bool:
    return (module_available(raw_status, object_list, "adxl345")
            and module_available(raw_status, object_list, "resonance_tester"))


def _short(value: Any, limit: int = 120) -> str:
    if value is None:
        return ""
    if isinstance(value, (dict, list, tuple)):
        text = json.dumps(value, sort_keys=True)
    else:
        text = str(value)
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) > limit:
        text = text[: limit - 3] + "..."
    return text


def extract_error_lines(messages: Iterable[Any], limit: int = 5) -> List[str]:
    """Pick recent error-ish gcode responses (from /server/gcode_store)."""
    found: List[str] = []
    for item in messages:
        if isinstance(item, dict):
            if item.get("type") not in (None, "response"):
                continue
            text = str(item.get("message") or "")
        else:
            text = str(item)
        stripped = text.strip()
        if not stripped:
            continue
        low = stripped.lower()
        is_error = (
            stripped.startswith("!!") or stripped.startswith("Error")
            or "shutdown" in low or "traceback" in low
            or "mcu 'mcu'" in low or "timer too close" in low
            or low.startswith("error:") or low.startswith("failed to")
        )
        if not is_error:
            continue
        clean = re.sub(r"^(//|!!)\s*", "", stripped)
        clean = re.sub(r"\s+", " ", clean)[:200]
        if clean and clean not in found:
            found.append(clean)
    return found[-limit:]


def _fmt_temp(obj: Any) -> Optional[Dict[str, Any]]:
    if not isinstance(obj, dict):
        return None
    temp = _as_float(obj.get("temperature"))
    if temp is None:
        return None
    out: Dict[str, Any] = {"current": round(temp, 2)}
    target = _as_float(obj.get("target"))
    if target is not None:
        out["target"] = round(target, 2)
    return out


def _tmc_summary(drv_status: Any) -> Dict[str, Any]:
    if not isinstance(drv_status, dict):
        return {"flags": [], "attention": [], "standstill": [], "ok": True, "reported": False}
    flags: List[str] = []
    for raw_key, val in sorted(drv_status.items()):
        key = str(raw_key).lower()
        if key in _TMC_NORMAL:
            continue
        try:
            if val in (None, 0, False):
                continue
        except Exception:
            pass
        flags.append(key)
    attention = [f for f in flags if f in _TMC_ATTENTION or f.startswith("ot")]
    standstill = [f for f in flags if f in _TMC_STANDSTILL]
    other = [f for f in flags if f not in attention and f not in standstill]
    return {
        "flags": flags,
        "attention": attention,
        "standstill": standstill,
        "other": other,
        "ok": not attention,
        "reported": True,
    }


def build_status(raw_status: Any, object_list: Optional[Sequence[str]] = None,
                 info: Optional[Dict[str, Any]] = None,
                 kernel: Optional[str] = None,
                 recent_errors: Optional[Sequence[str]] = None,
                 latest_resonance: Optional[Dict[str, Any]] = None,
                 output_dir: Optional[str] = None,
                 mesh_thresholds: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Build the structured status summary from raw Klipper/Moonraker data."""
    raw: Dict[str, Any] = raw_status if isinstance(raw_status, dict) else {}
    info = info if isinstance(info, dict) else {}
    objects = set(str(o) for o in (object_list or []))
    has_obj_list = bool(objects)
    sections = config_sections(raw)

    def obj(name: str) -> Dict[str, Any]:
        value = raw.get(name)
        return value if isinstance(value, dict) else {}

    warnings: List[str] = []
    errors: List[str] = []

    webhooks = obj("webhooks")
    state = webhooks.get("state") or info.get("state") or "unknown"
    state_message = webhooks.get("state_message") or info.get("state_message") or ""
    if state not in ("ready", "startup", "unknown"):
        errors.append("Klipper state is %s: %s" % (state, _short(state_message, 180)))
    elif state == "unknown":
        warnings.append("Klipper state not reported (is Klipper running?)")

    klippy_version = (
        info.get("klippy_version") or info.get("software_version")
        or info.get("klippy_app_version")
    )
    print_stats = obj("print_stats")
    print_summary = {
        "state": print_stats.get("state") or "unknown",
        "filename": os.path.basename(str(print_stats.get("filename") or "")),
        "print_duration": round(_as_float(print_stats.get("print_duration"), 0.0) or 0.0, 1),
    }
    if print_stats.get("message"):
        print_summary["message"] = _short(print_stats.get("message"), 160)
    if print_summary["state"] == "error":
        warnings.append("Last print ended in error: %s" % (print_summary.get("message") or "see console"))

    mcus: Dict[str, Any] = {}
    for mcu_name, label in (("mcu", "main"), ("mcu nozzle_mcu", "nozzle"), ("mcu leveling_mcu", "leveling")):
        data = obj(mcu_name)
        if not data or not any(v is not None for v in data.values()):
            continue
        stats = data.get("last_stats") if isinstance(data.get("last_stats"), dict) else {}
        entry: Dict[str, Any] = {
            "version": _short(data.get("mcu_version"), 80) or None,
            "build_versions": _short(data.get("mcu_build_versions"), 120) or None,
            "retransmit": int(_as_float(stats.get("bytes_retransmit"), 0.0) or 0),
            "invalid": int(_as_float(stats.get("bytes_invalid"), 0.0) or 0),
            "disconnected": bool(data.get("non_critical_disconnected")),
        }
        mcus[label] = entry
        if entry["disconnected"]:
            warnings.append("MCU %s reports non_critical_disconnected" % label)
        if entry["invalid"] > 0:
            errors.append("MCU %s has %d invalid bytes this session" % (label, entry["invalid"]))
        if entry["retransmit"] >= 10:
            warnings.append(
                "MCU %s has %d retransmitted bytes this session (serial noise or "
                "power; watch whether it keeps growing)" % (label, entry["retransmit"]))

    temperatures: Dict[str, Any] = {}
    for key, name in (("mcu", "temperature_sensor mcu_temp"), ("chamber", "temperature_sensor chamber_temp")):
        temp = _fmt_temp(obj(name))
        if temp is not None:
            temperatures[key] = temp
    for key, name in (("bed", "heater_bed"), ("nozzle", "extruder")):
        temp = _fmt_temp(obj(name))
        if temp is not None:
            temperatures[key] = temp

    tmc: Dict[str, Any] = {}
    tmc_entries: List[Tuple[str, Dict[str, Any]]] = []
    for name in sorted(raw.keys()):
        if not (name.startswith("tmc2209 ") or name.startswith("tmc2208 ") or
                name.startswith("tmc2130 ") or name.startswith("tmc5160 ")):
            continue
        if name not in objects and has_obj_list:
            continue
        data = obj(name)
        if not data:
            continue
        tmc_entries.append((name, data))
    for name, data in tmc_entries:
        driver, _, stepper = name.partition(" ")
        summary = _tmc_summary(data.get("drv_status"))
        current = _as_float(data.get("run_current"))
        if current is not None:
            summary["run_current"] = round(current, 3)
        tmc[stepper or name] = summary
        if summary.get("attention"):
            warnings.append(
                "TMC %s reports attention flags: %s" % (stepper, ", ".join(summary["attention"]))
            )

    cfg_root = obj("configfile").get("config")
    config = cfg_root if isinstance(cfg_root, dict) else {}
    axis_limits = {"axis_maximum": obj("toolhead").get("axis_maximum"),
                   "axis_minimum": obj("toolhead").get("axis_minimum")}
    mesh_raw = raw.get("bed_mesh")
    mesh = analyze_mesh(mesh_raw, thresholds=mesh_thresholds,
                        axis_limits=axis_limits)
    if not mesh.get("available"):
        saved_name, saved_view = _saved_mesh_view(mesh_raw)
        if saved_view is not None:
            mesh = analyze_mesh(saved_view, thresholds=mesh_thresholds,
                                axis_limits=axis_limits)
            mesh["saved_profile"] = saved_name
            mesh["loaded"] = False
    if mesh.get("available"):
        if mesh.get("status") == "warn":
            where = ""
            if mesh.get("saved_profile") and mesh.get("loaded") is False:
                where = " (saved profile %s)" % mesh["saved_profile"]
            warnings.append(
                "Bed mesh" + where + ": "
                + "; ".join(mesh.get("warnings") or ["check mesh"]))
    else:
        warnings.append("Bed mesh: no active mesh")

    input_shaper = obj("input_shaper")
    shaper_cfg = config.get("input_shaper")
    if not isinstance(shaper_cfg, dict):
        shaper_cfg = {}
    shaper: Dict[str, Any] = {}
    for axis, letter in (("x", "X"), ("y", "Y")):
        freq = _as_float(input_shaper.get("shaper_freq_" + axis))
        stype = input_shaper.get("shaper_type_" + axis)
        damping = _as_float(input_shaper.get("damping_ratio_" + axis))
        # zklippy can report the SAVE_CONFIG input_shaper values as null in
        # the live object while configfile.config still has them; fall back to
        # the saved configuration before declaring the shaper unreported.
        if freq is None:
            freq = _as_float(shaper_cfg.get("shaper_freq_" + axis))
        if stype is None:
            stype = shaper_cfg.get("shaper_type_" + axis)
        if damping is None:
            damping = _as_float(shaper_cfg.get("damping_ratio_" + axis))
        if freq is None and stype is None:
            continue
        shaper[axis] = {
            "type": str(stype) if stype else None,
            "freq": round(freq, 2) if freq is not None else None,
            "damping_ratio": round(damping, 3) if damping is not None else None,
        }
    if not shaper:
        warnings.append("input_shaper settings not reported")
    else:
        for axis, data in shaper.items():
            if data.get("freq") is None or (data.get("freq") or 0.0) <= 0.0:
                warnings.append("Input shaper %s is disabled (freq 0)" % axis.upper())

    adxl_raw = obj("adxl345")
    adxl = {
        "present": module_available(raw, object_list, "adxl345"),
        "resonance_tester": module_available(raw, object_list, "resonance_tester"),
        "is_active": adxl_raw.get("is_active") if isinstance(adxl_raw, dict) else None,
    }
    if not adxl["present"] or not adxl["resonance_tester"]:
        warnings.append("ADXL345/resonance_tester not available: TEST_RESONANCES will not run")

    capabilities: Dict[str, bool] = {}
    if has_obj_list or sections:
        for cap in _STATUS_CAPABILITIES:
            capabilities[cap] = module_available(raw, object_list, cap)

    lc_raw = obj("load_cell_probe")
    lc_cfg = config.get("load_cell_probe")
    if not isinstance(lc_cfg, dict):
        lc_cfg = {}
    load_cell: Dict[str, Any] = {}
    for key in ("is_calibrated", "counts_per_gram", "trigger_force", "force_safety_limit"):
        value = lc_raw.get(key)
        if value is None:
            value = lc_cfg.get(key)
        if value is None:
            continue
        if key in ("counts_per_gram", "trigger_force", "force_safety_limit"):
            value = _as_float(value)
            if value is None:
                continue
        load_cell[key] = value
    probe_raw = obj("probe")
    if probe_raw.get("last_z_result") is not None:
        load_cell["last_z_result"] = _as_float(probe_raw.get("last_z_result"))

    last_res: Optional[Dict[str, Any]] = None
    if isinstance(latest_resonance, dict):
        last_res = {
            "generated_utc": latest_resonance.get("generated_utc"),
            "band_hz": latest_resonance.get("band_hz"),
            "groups": [
                {
                    "axis": g.get("axis"),
                    "dominant_hz": g.get("dominant_hz"),
                    "shaper_candidates": g.get("shaper_candidates"),
                }
                for g in (latest_resonance.get("groups") or [])
                if isinstance(g, dict)
            ],
            "comparison": (
                {
                    "pair": latest_resonance["comparison"].get("pair"),
                    "verdict": latest_resonance["comparison"].get("verdict"),
                }
                if isinstance(latest_resonance.get("comparison"), dict) else None
            ),
            "artifacts": latest_resonance.get("artifacts") or {},
        }

    if recent_errors:
        for line in recent_errors:
            clean = _short(line, 180)
            if clean and clean not in errors:
                errors.append(clean)

    summary: Dict[str, Any] = {
        "version": VERSION,
        "generated_utc": utc_now_iso(),
        "klipper": {
            "state": state,
            "state_message": _short(state_message, 240),
            "version": _short(klippy_version, 120) or None,
        },
        "system": {"kernel": kernel} if kernel else {},
        "print": print_summary,
        "mcus": mcus,
        "temperatures": temperatures,
        "tmc": tmc,
        "bed_mesh": {k: v for k, v in mesh.items() if k != "text"},
        "input_shaper": shaper,
        "adxl": adxl,
        "load_cell": load_cell,
        "capabilities": capabilities,
        "last_resonance": last_res,
        "output_dir": output_dir,
        "warnings": warnings,
        "errors": errors,
    }
    summary["text"] = format_status_text(summary)
    return summary


def _temp_text(entry: Dict[str, Any]) -> str:
    cur = "%.1f" % entry["current"]
    if "target" in entry:
        return "%s/%.0f C" % (cur, entry["target"])
    return "%s C" % cur


def format_status_text(summary: Dict[str, Any]) -> str:
    lines: List[str] = []
    klipper = summary.get("klipper") or {}
    state = klipper.get("state", "unknown")
    version = klipper.get("version")
    head = "Datel OS diagnostics: Klipper %s" % state
    if version:
        head += " (%s)" % version
    kernel = (summary.get("system") or {}).get("kernel")
    if kernel:
        head += ", kernel %s" % kernel
    lines.append(head)
    if klipper.get("state_message") and state not in ("ready",):
        lines.append("  state: " + klipper["state_message"])
    pr = summary.get("print") or {}
    print_line = "Print: %s" % pr.get("state", "unknown")
    if pr.get("filename") and pr.get("state") in ("printing", "paused"):
        print_line += " (%s, %.0f s)" % (pr["filename"], pr.get("print_duration") or 0.0)
    lines.append(print_line)

    temps = summary.get("temperatures") or {}
    parts: List[str] = []
    for key, label in (("nozzle", "nozzle"), ("bed", "bed"), ("chamber", "chamber"), ("mcu", "mcu")):
        if key in temps:
            parts.append("%s %s" % (label, _temp_text(temps[key])))
    if parts:
        lines.append("Temps: " + ", ".join(parts))

    mcus = summary.get("mcus") or {}
    if mcus:
        mcu_parts = []
        for label in ("main", "nozzle", "leveling"):
            entry = mcus.get(label)
            if not entry:
                continue
            ver = entry.get("version") or "?"
            stats = "retx %d/invalid %d" % (entry.get("retransmit", 0), entry.get("invalid", 0))
            mcu_parts.append("%s %s (%s)" % (label, _short(ver, 36), stats))
        lines.append("MCUs: " + "; ".join(mcu_parts))

    tmc = summary.get("tmc") or {}
    if tmc:
        tmc_parts = []
        for stepper in sorted(tmc.keys()):
            data = tmc[stepper]
            if data.get("attention"):
                tmc_parts.append("%s:%s" % (stepper, "+".join(data["attention"])))
            elif data.get("standstill"):
                tmc_parts.append("%s:ok(standstill %s)" % (stepper, "+".join(data["standstill"])))
            else:
                tmc_parts.append("%s:ok" % stepper)
        lines.append("TMC: " + ", ".join(tmc_parts))

    shaper = summary.get("input_shaper") or {}
    if shaper:
        shaper_parts = []
        for axis in ("x", "y"):
            data = shaper.get(axis)
            if not data:
                continue
            freq = data.get("freq")
            stype = data.get("type") or "?"
            if freq is None or freq <= 0:
                shaper_parts.append("%s disabled" % axis.upper())
            else:
                extra = ""
                if data.get("damping_ratio") is not None:
                    extra = " (damping %.2f)" % data["damping_ratio"]
                shaper_parts.append("%s %s @ %.1f Hz%s" % (axis.upper(), stype, freq, extra))
        lines.append("Input shaper: " + ", ".join(shaper_parts))

    adxl = summary.get("adxl") or {}
    adxl_txt = "ADXL345 %s, resonance_tester %s" % (
        "present" if adxl.get("present") else "not found",
        "present" if adxl.get("resonance_tester") else "not found",
    )
    if adxl.get("is_active") is not None:
        adxl_txt += ", measuring" if adxl["is_active"] else ", idle"
    if not adxl.get("present"):
        adxl_txt += " (TEST_RESONANCES unavailable)"
    lines.append("Accelerometer: " + adxl_txt)

    mesh = summary.get("bed_mesh") or {}
    if mesh.get("available"):
        mesh_label = '"%s"' % (mesh.get("profile_name") or "(none)")
        if mesh.get("saved_profile") and mesh.get("loaded") is False:
            mesh_label += " (saved; not loaded)"
        lines.append(
            "Bed mesh: profile %s %dx%d, mean %+.3f mm, range %.3f mm (min %+.3f, max %+.3f), "
            "stdev %.3f mm, %s"
            % (
                mesh_label, mesh.get("cols", 0), mesh.get("rows", 0),
                mesh.get("mean", 0.0), mesh.get("range", 0.0), mesh.get("min", 0.0),
                mesh.get("max", 0.0), mesh.get("stdev", 0.0), mesh.get("status", "ok").upper(),
            )
        )
        if mesh.get("high_spots"):
            spots = mesh["high_spots"][:3]
            spot_txt = ", ".join(
                "(%s,%s) %+.2f mm" % (
                    "%.0f" % s["x"] if s.get("x") is not None else "?",
                    "%.0f" % s["y"] if s.get("y") is not None else "?",
                    s["delta"],
                )
                for s in spots
            )
            lines.append("  high spots: " + spot_txt)
    else:
        lines.append("Bed mesh: none active (run CX_PRINT_LEVELING_CALIBRATION)")

    load_cell = summary.get("load_cell") or {}
    if load_cell:
        lc_parts = []
        if load_cell.get("is_calibrated") is not None:
            lc_parts.append("calibrated=%s" % ("yes" if load_cell["is_calibrated"] else "no"))
        if load_cell.get("counts_per_gram") is not None:
            lc_parts.append("counts/g=%.1f" % float(load_cell["counts_per_gram"]))
        if load_cell.get("trigger_force") is not None:
            lc_parts.append("trigger=%.0f g" % float(load_cell["trigger_force"]))
        if lc_parts:
            lines.append("Load cell probe: " + ", ".join(lc_parts))

    last = summary.get("last_resonance")
    if isinstance(last, dict) and last.get("groups"):
        parts = []
        for group in last["groups"]:
            cand = (group.get("shaper_candidates") or {})
            hint = ""
            if cand.get("mzv"):
                hint = " (rough mzv %.1f Hz)" % cand["mzv"]
            parts.append("%s dominant %.1f Hz%s" % (group.get("axis"), group.get("dominant_hz") or 0.0, hint))
        line = "Last resonance report: %s - %s" % (last.get("generated_utc") or "?", "; ".join(parts))
        if isinstance(last.get("comparison"), dict) and last["comparison"].get("verdict"):
            line += " - " + str(last["comparison"]["verdict"])
        lines.append(line)
    else:
        lines.append("Last resonance report: none (run k1os-diag resonance --axis X --axis Y --yes)")

    caps = summary.get("capabilities") or {}
    if caps:
        notes = []
        if not caps.get("axis_twist_compensation"):
            notes.append("axis_twist_compensation unavailable in zklippy")
        if not caps.get("skew_correction"):
            notes.append("skew_correction unavailable in zklippy")
        if notes:
            lines.append("Capabilities: " + "; ".join(notes))

    for err in summary.get("errors") or []:
        lines.append("ERROR: " + err)
    for warning in summary.get("warnings") or []:
        lines.append("WARN: " + warning)
    if summary.get("output_dir"):
        lines.append("Reports directory: %s" % summary["output_dir"])
    return "\n".join(lines) + "\n"
