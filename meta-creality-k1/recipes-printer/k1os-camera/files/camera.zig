//! The camera, for everyone who wants its pictures as they are: the MJPEG
//! stream and the snapshots that uStreamer used to serve, and the frames the
//! encoder turns into H.264.
//!
//! The camera is open only while someone needs it: an MJPEG client, the
//! encoder, or a snapshot within the last minute (a timelapse asks for one
//! per layer, and the camera's exposure must not start over each time).
//!
//! Capturing itself is k1os-stream's (C): the same code that reads the K1's
//! camera for the encoder.
const std = @import("std");
const linux = std.os.linux;

pub const max_streams = 4;
const frame_bytes = 2 * 1024 * 1024;
/// one multipart part: headers and a frame
const part_bytes = 768 * 1024;
const linger_ms = 60_000;
/// frames to let pass after opening, while the camera finds its exposure
const warmup_frames = 4;
/// broken frames only, for this long: the camera is opened again
const broken_reopen_ms = 3000;
const boundary = "boundarydonotcross";

// ---- k1os-stream.h ----

const Camera = opaque {};
extern fn k1os_camera_open(dev: [*:0]const u8, width: c_uint, height: c_uint, fps: c_uint) ?*Camera;
extern fn k1os_camera_fd(cam: *const Camera) c_int;
extern fn k1os_camera_frame(cam: *Camera, data: *[*]const u8, len: *usize) c_int;
extern fn k1os_camera_close(cam: ?*Camera) void;

// ---- libc ----

const PollFd = extern struct { fd: c_int, events: i16, revents: i16 = 0 };
const poll_in = 0x1;
const poll_out = 0x4;
const Mutex = extern struct {
    storage: [40]u8 align(8) = @splat(0),
    fn lock(m: *Mutex) void {
        _ = pthread_mutex_lock(m);
    }
    fn unlock(m: *Mutex) void {
        _ = pthread_mutex_unlock(m);
    }
};
extern fn pthread_mutex_lock(m: *Mutex) c_int;
extern fn pthread_mutex_unlock(m: *Mutex) c_int;
extern fn poll(fds: [*]PollFd, count: c_ulong, timeout_ms: c_int) c_int;
extern fn fcntl(fd: c_int, cmd: c_int, ...) c_int;
extern fn write(fd: c_int, buf: [*]const u8, len: usize) isize;
extern fn close(fd: c_int) c_int;
extern fn usleep(usec: c_uint) c_int;
extern fn eventfd(initval: c_uint, flags: c_int) c_int;
extern fn dprintf(fd: c_int, fmt: [*:0]const u8, ...) c_int;
extern fn __errno_location() *c_int;

fn nowMs() i64 {
    var ts: linux.timespec = undefined;
    _ = linux.clock_gettime(.MONOTONIC, &ts);
    return @as(i64, ts.sec) * 1000 + @divTrunc(@as(i64, ts.nsec), 1_000_000);
}

// ---- settings ----

pub const Settings = struct {
    device: [64:0]u8 = @splat(0),
    width: u32 = 1280,
    height: u32 = 720,
    fps: u32 = 8,
    /// the most frames a second an MJPEG client gets; 0: every frame
    mjpeg_fps: u32 = 15,
};

/// Asked every time the camera is opened, so that a changed setting applies
/// without a restart. False when there is no camera to open.
pub var settings: *const fn (*Settings) bool = undefined;
/// Does anyone beside the clients here need frames (the encoder)?
pub var needed_elsewhere: *const fn () bool = undefined;

// ---- the newest frame ----

/// Guards `frame`, `frame_len`, `frame_seq` and `frame_ms`.
var frame_mutex: Mutex = .{};
var frame: [frame_bytes]u8 = undefined;
var frame_len: usize = 0;
/// counts frames since the camera was opened; 0 while it is closed
var frame_seq: u32 = 0;
var frame_ms: i64 = 0;
var frames_total = std.atomic.Value(u32).init(0);
var is_open = std.atomic.Value(bool).init(false);
/// the clock's low 32 bits at the last snapshot request
var snapshot_asked_ms = std.atomic.Value(u32).init(0);
var snapshot_asked = std.atomic.Value(bool).init(false);

fn clock32() u32 {
    return @truncate(@as(u64, @intCast(nowMs())));
}

/// The newest frame, copied into `out`. Opens the camera when it is closed
/// and waits for it; null after five seconds without a frame, or when the
/// frame does not fit.
pub fn snapshot(out: []u8) ?[]u8 {
    snapshot_asked_ms.store(clock32(), .seq_cst);
    snapshot_asked.store(true, .seq_cst);
    var waited: u32 = 0;
    while (waited < 5000) : (waited += 20) {
        frame_mutex.lock();
        const fresh = frame_seq > warmup_frames and nowMs() - frame_ms < 2000;
        if (fresh) {
            defer frame_mutex.unlock();
            if (frame_len > out.len) return null;
            @memcpy(out[0..frame_len], frame[0..frame_len]);
            return out[0..frame_len];
        }
        frame_mutex.unlock();
        _ = usleep(20_000);
    }
    return null;
}

// The encoder takes its frames here (k1os_stream_hooks.frame and
// frame_done). The frame stays locked while the encoder copies it. It makes
// a picture when a frame comes, not by a clock of its own, so it waits on
// `frame_event` (k1os_stream_hooks.frame_fd): an eventfd that the camera
// thread adds one to for every frame.

var encoder_seq: u32 = 0;
var frame_event: c_int = -1;

/// Once, before the camera thread and the encoder run. False when there is
/// no descriptor to be had.
pub fn init() bool {
    frame_event = eventfd(0, linux.EFD.CLOEXEC | linux.EFD.NONBLOCK);
    return frame_event >= 0;
}

pub fn frameFd() c_int {
    return frame_event;
}

pub fn hookFrame(_: ?*anyopaque, data: *[*]const u8, len: *usize) callconv(.c) c_int {
    frame_mutex.lock();
    if (frame_seq == 0 or frame_seq == encoder_seq or frame_len == 0) {
        frame_mutex.unlock();
        return 0;
    }
    encoder_seq = frame_seq;
    data.* = &frame;
    len.* = frame_len;
    return 1;
}

pub fn hookDone(_: ?*anyopaque) callconv(.c) void {
    frame_mutex.unlock();
}

// ---- MJPEG clients ----

const Stream = struct {
    fd: c_int = -1,
    /// what of the current part has not been sent yet
    pending: usize = 0,
    sent: usize = 0,
    /// when the next frame is due, see `takesFrame`; 0: at once
    due_ms: i64 = 0,
};

/// Milliseconds between two frames of an MJPEG client; 0: every frame. Set
/// when the camera is opened, read by the camera thread only.
var mjpeg_interval_ms: i64 = 0;

/// Is a frame that arrives at `now` one for a client whose next frame is due
/// at `due.*`? Moves `due.*` on when it is. A frame up to a quarter of the
/// interval early counts, so that 15 frames a second out of the camera's 30
/// are every second frame and not, with a little jitter, every third; a
/// client that fell behind starts over from `now` and gets no burst.
fn takesFrame(due: *i64, now: i64, interval: i64) bool {
    if (interval <= 0) return true;
    if (now + @divTrunc(interval, 4) < due.*) return false;
    due.* = if (due.* == 0 or now - due.* > interval) now + interval else due.* + interval;
    return true;
}

/// Guards `streams` and their buffers.
var streams_mutex: Mutex = .{};
var streams: [max_streams]Stream = @splat(.{});
var parts: [max_streams][part_bytes]u8 = undefined;

fn streamCount() u32 {
    var n: u32 = 0;
    streams_mutex.lock();
    for (streams) |s| {
        if (s.fd >= 0) n += 1;
    }
    streams_mutex.unlock();
    return n;
}

/// Takes over a client's socket and sends it every frame from now on, as
/// "multipart/x-mixed-replace". False when all places are taken; the socket
/// then stays the caller's.
pub fn addStream(fd: c_int) bool {
    const head = "HTTP/1.1 200 OK\r\nContent-Type: multipart/x-mixed-replace;boundary=" ++ boundary ++ "\r\n" ++
        "Cache-Control: no-store, no-cache, must-revalidate\r\nPragma: no-cache\r\nAccess-Control-Allow-Origin: *\r\nConnection: close\r\n\r\n";
    streams_mutex.lock();
    defer streams_mutex.unlock();
    for (&streams, 0..) |*s, i| {
        if (s.fd >= 0) continue;
        const nonblock: c_int = @bitCast(@as(u32, @bitCast(linux.O{ .NONBLOCK = true })));
        _ = fcntl(fd, linux.F.SETFL, nonblock);
        @memcpy(parts[i][0..head.len], head);
        s.* = .{ .fd = fd, .pending = head.len };
        return true;
    }
    return false;
}

/// Sends what a client still has pending, as far as its socket takes it.
fn flush(s: *Stream, part: []const u8) void {
    while (s.sent < s.pending) {
        const n = write(s.fd, part.ptr + s.sent, s.pending - s.sent);
        if (n > 0) {
            s.sent += @intCast(n);
            continue;
        }
        if (n < 0 and __errno_location().* == @intFromEnum(linux.E.AGAIN)) return;
        _ = close(s.fd);
        s.* = .{};
        return;
    }
    s.pending = 0;
    s.sent = 0;
}

/// Gives every client the new frame, except those that have not taken the
/// previous one yet: a slow client sees fewer frames, never an old queue.
/// With a limit on the MJPEG frame rate a client also skips the frames that
/// come before its next one is due; the encoder still gets every frame.
fn distribute(jpeg: []const u8) void {
    streams_mutex.lock();
    defer streams_mutex.unlock();
    const now = nowMs();
    for (&streams, 0..) |*s, i| {
        if (s.fd < 0) continue;
        if (s.pending == 0 and takesFrame(&s.due_ms, now, mjpeg_interval_ms)) {
            const head = std.fmt.bufPrint(&parts[i], "--" ++ boundary ++ "\r\nContent-Type: image/jpeg\r\nContent-Length: {d}\r\n\r\n", .{jpeg.len}) catch unreachable;
            if (head.len + jpeg.len + 2 <= part_bytes) {
                @memcpy(parts[i][head.len..][0..jpeg.len], jpeg);
                parts[i][head.len + jpeg.len ..][0..2].* = "\r\n".*;
                s.pending = head.len + jpeg.len + 2;
            }
        }
        flush(s, &parts[i]);
    }
}

fn flushAll() void {
    streams_mutex.lock();
    defer streams_mutex.unlock();
    for (&streams, 0..) |*s, i| {
        if (s.fd >= 0 and s.pending > 0) flush(s, &parts[i]);
    }
}

// ---- broken frames ----
//
// On 29 Nov 2026 the K1's camera sent 4-byte frames (03 11 00 3f) instead of
// pictures for the last 17 minutes of a print, and every snapshot of the
// timelapse in that time was one of them. A frame is passed on only when it
// is a whole JPEG; when nothing but broken frames come for a few seconds,
// the camera is opened again.

/// A whole JPEG: the start marker FF D8 and, the padding zeros cut off
/// before, the end marker FF D9
pub fn isJpeg(data: []const u8) bool {
    return data.len >= 4 and data[0] == 0xff and data[1] == 0xd8 and
        data[data.len - 2] == 0xff and data[data.len - 1] == 0xd9;
}

/// The broken frames of the time the camera is open: they are logged once
/// when they start, with the first one's size and first bytes, and counted
/// when good frames come again
const Broken = struct {
    count: u32 = 0,
    /// when the last good frame came (or the camera was opened)
    good_ms: i64 = 0,

    fn reset(b: *Broken, now: i64) void {
        b.* = .{ .good_ms = now };
    }

    /// A good frame: logs how many broken ones were left out before it
    fn good(b: *Broken, now: i64) void {
        if (b.count > 0) _ = dprintf(2, "k1os-camera: pictures again after %u broken frames\n", b.count);
        b.count = 0;
        b.good_ms = now;
    }

    /// A broken frame; true when it is time to open the camera again
    fn broken(b: *Broken, data: []const u8, now: i64) bool {
        if (b.count == 0) {
            var bytes: [4]u8 = @splat(0);
            const n = @min(data.len, 4);
            @memcpy(bytes[0..n], data[0..n]);
            _ = dprintf(2, "k1os-camera: broken frame (%u bytes: %02x %02x %02x %02x), not passed on\n", @as(c_uint, @intCast(@min(data.len, std.math.maxInt(c_uint)))), @as(c_uint, bytes[0]), @as(c_uint, bytes[1]), @as(c_uint, bytes[2]), @as(c_uint, bytes[3]));
        }
        b.count +%= 1;
        return now - b.good_ms >= broken_reopen_ms;
    }
};

// ---- the camera thread ----

fn needed() bool {
    if (streamCount() > 0 or needed_elsewhere()) return true;
    return snapshot_asked.load(.seq_cst) and clock32() -% snapshot_asked_ms.load(.seq_cst) < linger_ms;
}

pub const Status = struct { open: bool, frames: u32, streams: u32 };

pub fn status() Status {
    return .{ .open = is_open.load(.seq_cst), .frames = frames_total.load(.seq_cst), .streams = streamCount() };
}

pub fn task(_: ?*anyopaque) callconv(.c) ?*anyopaque {
    var camera: ?*Camera = null;
    var bad: Broken = .{};
    while (true) {
        if (!needed()) {
            if (camera) |cam| {
                k1os_camera_close(cam);
                camera = null;
                is_open.store(false, .seq_cst);
                frame_mutex.lock();
                frame_seq = 0;
                frame_len = 0;
                frame_mutex.unlock();
                _ = dprintf(2, "k1os-camera: camera closed\n");
            }
            _ = usleep(50_000);
            continue;
        }
        const cam = camera orelse opened: {
            var wanted: Settings = .{};
            const cam = if (settings(&wanted)) k1os_camera_open(&wanted.device, wanted.width, wanted.height, wanted.fps) else null;
            if (cam == null) {
                // no camera plugged in, or someone else has it
                _ = usleep(2_000_000);
                continue;
            }
            _ = dprintf(2, "k1os-camera: camera %s open, %ux%u at %u fps, MJPEG clients up to %u\n", @as([*:0]const u8, &wanted.device), wanted.width, wanted.height, wanted.fps, if (wanted.mjpeg_fps == 0 or wanted.mjpeg_fps > wanted.fps) wanted.fps else wanted.mjpeg_fps);
            mjpeg_interval_ms = if (wanted.mjpeg_fps == 0 or wanted.mjpeg_fps >= wanted.fps) 0 else @divTrunc(1000, @as(i64, wanted.mjpeg_fps));
            camera = cam;
            is_open.store(true, .seq_cst);
            bad.reset(nowMs());
            break :opened cam.?;
        };

        var p = [1]PollFd{.{ .fd = k1os_camera_fd(cam), .events = poll_in }};
        _ = poll(&p, 1, 100);
        var data: [*]const u8 = undefined;
        var len: usize = 0;
        const got = k1os_camera_frame(cam, &data, &len);
        if (got < 0) {
            k1os_camera_close(cam);
            camera = null;
            is_open.store(false, .seq_cst);
            frame_mutex.lock();
            frame_seq = 0;
            frame_len = 0;
            frame_mutex.unlock();
            _ = dprintf(2, "k1os-camera: camera lost\n");
            _ = usleep(1_000_000);
            continue;
        }
        // the camera pads its frames with zeros behind the end marker
        while (got > 0 and len > 2 and data[len - 1] == 0) len -= 1;
        if (got > 0 and !isJpeg(data[0..len])) {
            if (bad.broken(data[0..len], nowMs())) {
                // broken frames only: start the camera over
                k1os_camera_close(cam);
                camera = null;
                is_open.store(false, .seq_cst);
                frame_mutex.lock();
                frame_seq = 0;
                frame_len = 0;
                frame_mutex.unlock();
                _ = dprintf(2, "k1os-camera: %u broken frames and no picture for %d s, opening the camera again\n", bad.count, @as(c_int, broken_reopen_ms / 1000));
                bad.count = 0;
                _ = usleep(500_000);
                continue;
            }
            flushAll();
        } else if (got > 0 and len <= frame_bytes) {
            bad.good(nowMs());
            frame_mutex.lock();
            @memcpy(frame[0..len], data[0..len]);
            frame_len = len;
            frame_seq +%= 1;
            if (frame_seq == 0) frame_seq = warmup_frames + 1;
            frame_ms = nowMs();
            // Counted while the frame is still locked: the encoder then never
            // holds a frame whose count it has yet to read.
            const one: u64 = 1;
            _ = write(frame_event, @ptrCast(&one), @sizeOf(u64));
            frame_mutex.unlock();
            _ = frames_total.fetchAdd(1, .seq_cst);
            // only this thread writes `frame`, so it can read it unlocked
            distribute(frame[0..len]);
        } else flushAll();
    }
}

test "whole JPEGs only" {
    try std.testing.expect(isJpeg(&.{ 0xff, 0xd8, 0x00, 0x11, 0xff, 0xd9 }));
    // the frame of 29 Nov 2026
    try std.testing.expect(!isJpeg(&.{ 0x03, 0x11, 0x00, 0x3f }));
    // cut off before its end
    try std.testing.expect(!isJpeg(&.{ 0xff, 0xd8, 0xff, 0xe0, 0x00, 0x10 }));
    try std.testing.expect(!isJpeg(&.{ 0xff, 0xd8 }));
    try std.testing.expect(!isJpeg(&.{}));
}

test "broken frames: reopened after a while, counted until a good one" {
    var b: Broken = .{};
    b.reset(1000);
    const junk = [_]u8{ 0x03, 0x11, 0x00, 0x3f };
    try std.testing.expect(!b.broken(&junk, 1100));
    try std.testing.expect(!b.broken(&junk, 3999));
    try std.testing.expect(b.broken(&junk, 4000));
    try std.testing.expectEqual(@as(u32, 3), b.count);
    b.good(4100);
    try std.testing.expectEqual(@as(u32, 0), b.count);
    try std.testing.expect(!b.broken(&junk, 5000));
}

test "an MJPEG client limited to 15 frames takes every second of 30" {
    var due: i64 = 0;
    var taken: u32 = 0;
    var i: i64 = 0;
    // 30 frames a second with a few milliseconds of jitter
    while (i < 300) : (i += 1) {
        const jitter: i64 = @mod(i * 7, 5) - 2;
        if (takesFrame(&due, 1000 + @divTrunc(i * 1000, 30) + jitter, 66)) taken += 1;
    }
    try std.testing.expect(taken >= 148 and taken <= 152);
}

test "no limit, a slow camera and a client that fell behind" {
    var due: i64 = 0;
    try std.testing.expect(takesFrame(&due, 5, 0));
    try std.testing.expect(takesFrame(&due, 6, 0));
    // 8 frames a second against a limit of 15: every frame
    due = 0;
    var t: i64 = 1000;
    while (t < 3000) : (t += 125) try std.testing.expect(takesFrame(&due, t, 66));
    // ten seconds without a frame taken: one frame, not a burst
    try std.testing.expect(takesFrame(&due, 20_000, 66));
    try std.testing.expect(!takesFrame(&due, 20_010, 66));
}
