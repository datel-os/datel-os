#!/usr/bin/env python3
"""Install the Creality K1C Cura printer definition and profile into Cura's user
configuration directory (cross-platform, standard library only).

What it installs, per Cura configuration directory (for example
``%APPDATA%/cura/5.14`` on Windows, ``~/Library/Application Support/Cura/5.14``
on macOS, ``~/.local/share/cura/5.14`` on Linux):

  definitions/creality_k1c.def.json
  extruders/creality_k1c_extruder_0.def.json
  variants/creality_k1c_0.4.inst.cfg
  quality_changes/<container>.inst.cfg   (the containers of every
                                          profiles/*.curaprofile, unless
                                          --no-profiles is given)

Cura picks these up on its next start; no file inside Cura's installation
directory is touched.  The same .curaprofile files can also be imported by hand
with Preferences > Configure Cura > Profiles > Import (or by dragging them
onto the Cura window).

Usage:
  python3 install_cura_profiles.py                      # auto-detect, install
  python3 install_cura_profiles.py --list               # show detected dirs
  python3 install_cura_profiles.py --dry-run
  python3 install_cura_profiles.py --cura-config-dir "C:/.../cura/5.14"
  python3 install_cura_profiles.py --all                # every detected version
  python3 install_cura_profiles.py --uninstall
  python3 install_cura_profiles.py --no-profiles        # definition only

Exit codes: 0 = ok, 1 = nothing installed / an error, 2 = bad usage.
"""
import argparse
import os
import re
import shutil
import sys
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
PROFILES_DIR = os.path.dirname(HERE)
CURA_DIR = os.path.join(PROFILES_DIR, "cura")
DEFINITION_ID = "creality_k1c"
OWNED_NAMES = (
    DEFINITION_ID + ".def.json",
    DEFINITION_ID + "_extruder_0.def.json",
    DEFINITION_ID + "_0.4.inst.cfg",
)
# container id prefixes written into quality_changes/ (uninstall matches these)
QUALITY_PREFIXES = (
    "custom_%s_" % DEFINITION_ID,
    "custom_extruder_1_%s_" % DEFINITION_ID,
)


def candidate_cura_dirs():
    """Return the Cura user configuration directories found on this system."""
    found = []
    home = os.path.expanduser("~")
    if sys.platform.startswith("win"):
        appdata = os.environ.get("APPDATA")
        if appdata:
            found += version_dirs(os.path.join(appdata, "cura"))
    elif sys.platform == "darwin":
        found += version_dirs(os.path.join(home, "Library", "Application Support", "Cura"))
    else:
        found += version_dirs(os.path.join(home, ".local", "share", "cura"))
        found += version_dirs(os.path.join(home, ".config", "cura"))
        # Flatpak and Snap packages keep their own home directories.
        found += version_dirs(os.path.join(home, ".var", "app", "com.ultimaker.cura", "data", "cura"))
        found += version_dirs(os.path.join(home, "snap", "cura", "current", ".local", "share", "cura"))
    # keep order, drop duplicates
    seen, out = set(), []
    for d in found:
        key = os.path.normcase(os.path.abspath(d))
        if key not in seen:
            seen.add(key)
            out.append(d)
    return out


def version_dirs(base):
    """Return the version sub-directories of a Cura configuration root
    (e.g. .../cura/5.14), newest last, or [] if the root has none."""
    if not os.path.isdir(base):
        return []
    versions = []
    for name in os.listdir(base):
        full = os.path.join(base, name)
        if os.path.isdir(full) and re.match(r"^\d+\.\d+$", name):
            versions.append((tuple(int(p) for p in name.split(".")), full))
    versions.sort()
    return [full for _, full in versions]


def install_plan(cura_dir, with_profiles=True):
    """Return [(source_kind, source, destination, data_or_None)]."""
    plan = [
        ("file", os.path.join(CURA_DIR, "definitions", DEFINITION_ID + ".def.json"),
         os.path.join(cura_dir, "definitions", DEFINITION_ID + ".def.json"), None),
        ("file", os.path.join(CURA_DIR, "extruders", DEFINITION_ID + "_extruder_0.def.json"),
         os.path.join(cura_dir, "extruders", DEFINITION_ID + "_extruder_0.def.json"), None),
        ("file", os.path.join(CURA_DIR, "variants", DEFINITION_ID + "_0.4.inst.cfg"),
         os.path.join(cura_dir, "variants", DEFINITION_ID + "_0.4.inst.cfg"), None),
    ]
    if with_profiles:
        pdir = os.path.join(CURA_DIR, "profiles")
        if os.path.isdir(pdir):
            for fname in sorted(os.listdir(pdir)):
                if not fname.endswith(".curaprofile"):
                    continue
                with zipfile.ZipFile(os.path.join(pdir, fname)) as z:
                    for entry in sorted(z.namelist()):
                        plan.append(("zip", os.path.join(pdir, fname),
                                     os.path.join(cura_dir, "quality_changes", entry + ".inst.cfg"),
                                     z.read(entry)))
    return plan


def read_source(kind, source, data):
    if kind == "zip":
        return data
    with open(source, "rb") as f:
        return f.read()


def do_install(cura_dir, with_profiles, dry_run, force, verbose=True):
    if not os.path.isdir(cura_dir):
        print("not a directory: %s" % cura_dir, file=sys.stderr)
        return False
    # A user configuration directory is writable and holds cura.cfg, cura.log or
    # the resource folders.  Refuse Cura's installation directory (read-only,
    # with share/cura or plugins next to the program) and other non-config dirs.
    looks_like_install = (os.path.isdir(os.path.join(cura_dir, "share", "cura")) or
                          os.path.isfile(os.path.join(cura_dir, "UltiMaker Cura.exe")) or
                          os.path.isfile(os.path.join(cura_dir, "CuraEngine.exe")))
    has_config_marker = any(os.path.exists(os.path.join(cura_dir, n)) for n in
                            ("cura.cfg", "cura.log", "definitions", "quality_changes",
                             "machine_instances", "extruders"))
    if looks_like_install or not has_config_marker:
        print("refusing %s: that does not look like Cura's user configuration folder.\n"
              "Pass the folder that holds cura.cfg (for example %%APPDATA%%\\cura\\5.14,\n"
              "~/Library/Application Support/Cura/5.14 or ~/.local/share/cura/5.14)." % cura_dir,
              file=sys.stderr)
        return False
    plan = install_plan(cura_dir, with_profiles)
    ok = True
    installed = skipped = same = 0
    for kind, source, dest, data in plan:
        blob = read_source(kind, source, data)
        label = os.path.relpath(dest, cura_dir)
        if os.path.exists(dest):
            with open(dest, "rb") as f:
                if f.read() == blob:
                    same += 1
                    if verbose:
                        print("  up to date: %s" % label)
                    continue
            if not force:
                skipped += 1
                print("  exists with different content, not overwritten (use --force): %s" % label)
                continue
        if dry_run:
            installed += 1
            print("  would install: %s" % label)
            continue
        try:
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            with open(dest, "wb") as f:
                f.write(blob)
        except OSError as exc:
            print("  cannot write %s: %s" % (dest, exc), file=sys.stderr)
            ok = False
            continue
        installed += 1
        if verbose:
            print("  installed: %s" % label)
    print("%s: %d installed, %d already up to date, %d skipped" % (cura_dir, installed, same, skipped))
    return ok


def do_uninstall(cura_dir, with_profiles, dry_run):
    removed = 0
    targets = [
        os.path.join(cura_dir, "definitions", OWNED_NAMES[0]),
        os.path.join(cura_dir, "extruders", OWNED_NAMES[1]),
        os.path.join(cura_dir, "variants", OWNED_NAMES[2]),
    ]
    qdir = os.path.join(cura_dir, "quality_changes")
    if with_profiles and os.path.isdir(qdir):
        for name in sorted(os.listdir(qdir)):
            if name.endswith(".inst.cfg") and name.startswith(QUALITY_PREFIXES):
                targets.append(os.path.join(qdir, name))
    for dest in targets:
        if os.path.exists(dest):
            if dry_run:
                print("  would remove: %s" % os.path.relpath(dest, cura_dir))
            else:
                os.remove(dest)
                print("  removed: %s" % os.path.relpath(dest, cura_dir))
            removed += 1
    print("%s: %d file(s) %s" % (cura_dir, removed, "would be removed" if dry_run else "removed"))
    return True


def main():
    ap = argparse.ArgumentParser(
        description="Install the Creality K1C Cura printer definition and profile into Cura's user configuration.")
    ap.add_argument("--cura-config-dir", action="append", default=[],
                    help="Cura user configuration directory (the one holding cura.cfg, cura.log, "
                         "definitions/, quality_changes/); may be given more than once")
    ap.add_argument("--list", action="store_true", help="list detected Cura configuration directories and exit")
    ap.add_argument("--all", action="store_true", help="use every detected Cura version instead of the newest")
    ap.add_argument("--dry-run", action="store_true", help="show what would be done, change nothing")
    ap.add_argument("--force", action="store_true", help="overwrite files that exist with different content")
    ap.add_argument("--no-profiles", action="store_true", help="install only the printer definition, not the profiles")
    ap.add_argument("--uninstall", action="store_true", help="remove the files this script installed")
    args = ap.parse_args()

    if args.cura_config_dir:
        targets = [os.path.abspath(os.path.expanduser(d)) for d in args.cura_config_dir]
    else:
        targets = candidate_cura_dirs()
        if not args.all and targets:
            targets = [targets[-1]]
    if args.list:
        if not targets:
            print("no Cura user configuration directory found")
            return 1
        for t in targets:
            print(t)
        return 0
    if not targets:
        print("No Cura user configuration directory found.\n"
              "Start Cura once, or pass --cura-config-dir pointing at the folder that holds cura.cfg\n"
              "(Windows: %APPDATA%\\cura\\5.14, macOS: ~/Library/Application Support/Cura/5.14,\n"
              "Linux: ~/.local/share/cura/5.14).", file=sys.stderr)
        return 1

    print("K1C Cura profile from %s" % PROFILES_DIR)
    ok = True
    for t in targets:
        if args.uninstall:
            ok = do_uninstall(t, not args.no_profiles, args.dry_run) and ok
        else:
            ok = do_install(t, not args.no_profiles, args.dry_run, args.force) and ok
    if not args.uninstall:
        print("\nNext: start (or restart) Cura, add a printer and pick \"Creality K1C\" with the\n"
              "0.4 mm nozzle. The profile appears in the print settings list as \"K1C PLA 0.20 Standard\"\n"
              "(Quality: Custom). Filament: Generic PLA.\n"
              "The .curaprofile files in %s can also be imported by hand." % os.path.join(CURA_DIR, "profiles"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
