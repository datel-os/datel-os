// k1os-metrics: Prometheus metrics of the printer and its system.
//
// One process, one thread, no state between scrapes. Every GET /metrics
// asks zklippy's API socket (/tmp/klippy_uds) for the objects it lists
// (only the attributes exported below, never configfile or an MCU's
// kconfig), reads /proc and statvfs, and answers in Prometheus' text format.
// Moonraker's socket gives what only it knows: the temperature supervisor's
// state and the totals of the job history.
// Nothing runs between scrapes, and the HTTP server is not in zklippy's
// process: a slow scraper can delay this program, never a step.
//
//   k1os-metrics [--port 9101] [--api /tmp/klippy_uds]
//                [--moonraker /usr/data/k1os/printer_data/comms/moonraker.sock] [--once]
//
// --once prints one scrape on stdout and exits (for a test by hand).

const std = @import("std");
const builtin = @import("builtin");
const c = std.c;
const Allocator = std.mem.Allocator;
const J = std.json.Value;

const is_linux = builtin.os.tag == .linux;

// ---- output ----------------------------------------------------------------

pub const Kind = enum { gauge, counter };
pub const Label = [2][]const u8;

fn L(name: []const u8, val: []const u8) Label {
    return .{ name, val };
}

const Family = struct {
    kind: Kind,
    help: []const u8,
    body: std.ArrayList(u8) = .empty,
};

/// Samples grouped by family (the text format wants a family's samples
/// together), in the order the families first appear.
pub const Out = struct {
    a: Allocator,
    families: std.StringArrayHashMapUnmanaged(Family) = .empty,

    pub fn add(self: *Out, name: []const u8, kind: Kind, help: []const u8, labels: []const Label, v: f64) !void {
        const gop = try self.families.getOrPut(self.a, name);
        if (!gop.found_existing) gop.value_ptr.* = .{ .kind = kind, .help = help };
        const b = &gop.value_ptr.body;
        try b.appendSlice(self.a, name);
        if (labels.len > 0) {
            try b.append(self.a, '{');
            for (labels, 0..) |l, i| {
                if (i > 0) try b.append(self.a, ',');
                try b.appendSlice(self.a, l[0]);
                try b.appendSlice(self.a, "=\"");
                for (l[1]) |ch| switch (ch) {
                    '\\' => try b.appendSlice(self.a, "\\\\"),
                    '"' => try b.appendSlice(self.a, "\\\""),
                    '\n' => try b.appendSlice(self.a, "\\n"),
                    else => try b.append(self.a, ch),
                };
                try b.append(self.a, '"');
            }
            try b.append(self.a, '}');
        }
        try b.append(self.a, ' ');
        try writeValue(self.a, b, v);
        try b.append(self.a, '\n');
    }

    pub fn gauge(self: *Out, name: []const u8, help: []const u8, labels: []const Label, v: f64) !void {
        try self.add(name, .gauge, help, labels, v);
    }

    pub fn counter(self: *Out, name: []const u8, help: []const u8, labels: []const Label, v: f64) !void {
        try self.add(name, .counter, help, labels, v);
    }

    pub fn render(self: *Out) ![]u8 {
        var text: std.ArrayList(u8) = .empty;
        var it = self.families.iterator();
        while (it.next()) |e| {
            try text.print(self.a, "# HELP {s} {s}\n# TYPE {s} {s}\n", .{ e.key_ptr.*, e.value_ptr.help, e.key_ptr.*, @tagName(e.value_ptr.kind) });
            try text.appendSlice(self.a, e.value_ptr.body.items);
        }
        return text.items;
    }
};

fn writeValue(a: Allocator, b: *std.ArrayList(u8), v: f64) !void {
    if (std.math.isNan(v)) return b.appendSlice(a, "NaN");
    if (std.math.isInf(v)) return b.appendSlice(a, if (v > 0) "+Inf" else "-Inf");
    if (v == @floor(v) and @abs(v) < 1e15) return b.print(a, "{d}", .{@as(i64, @intFromFloat(v))});
    try b.print(a, "{d}", .{v});
}

// ---- helpers ---------------------------------------------------------------

fn readFile(a: Allocator, path: []const u8) ?[]u8 {
    const p = a.dupeSentinel(u8, path, 0) catch return null;
    const fd = c.open(p, .{ .ACCMODE = .RDONLY });
    if (fd < 0) return null;
    defer _ = c.close(fd);
    var out: std.ArrayList(u8) = .empty;
    var chunk: [4096]u8 = undefined;
    while (out.items.len < 4 << 20) {
        const n = c.read(fd, &chunk, chunk.len);
        if (n < 0) return null;
        if (n == 0) break;
        out.appendSlice(a, chunk[0..@intCast(n)]) catch return null;
    }
    return out.items;
}

fn parseNum(s: []const u8) ?f64 {
    const t = std.mem.trimEnd(u8, s, ".");
    return std.fmt.parseFloat(f64, t) catch null;
}

fn jnum(v: ?J) ?f64 {
    const x = v orelse return null;
    return switch (x) {
        .integer => |i| @floatFromInt(i),
        .float => |f| f,
        .number_string => |s| std.fmt.parseFloat(f64, s) catch null,
        .bool => |b| if (b) 1 else 0,
        else => null,
    };
}

fn jget(obj: J, key: []const u8) ?J {
    if (obj != .object) return null;
    return obj.object.get(key);
}

/// "mcu nozzle_mcu" -> "nozzle_mcu"; "mcu" -> "mcu"
fn instanceName(obj_name: []const u8) []const u8 {
    const i = std.mem.indexOfScalar(u8, obj_name, ' ') orelse return obj_name;
    return obj_name[i + 1 ..];
}

fn prefixOf(obj_name: []const u8) []const u8 {
    const i = std.mem.indexOfScalar(u8, obj_name, ' ') orelse return obj_name;
    return obj_name[0..i];
}

fn sanitize(a: Allocator, s: []const u8) ![]u8 {
    const out = try a.dupe(u8, s);
    for (out) |*ch| {
        if (!std.ascii.isAlphanumeric(ch.*) and ch.* != '_') ch.* = '_';
    }
    return out;
}

// ---- Klipper (zklippy's API socket) ---------------------------------------

/// The attributes asked for an object, or null when it is not exported.
/// Object kinds are Klipper's config section names.
pub fn attributesFor(obj_name: []const u8) ?[]const []const u8 {
    const p = prefixOf(obj_name);
    const eq = std.mem.eql;
    if (eq(u8, obj_name, "webhooks")) return &.{"state"};
    if (eq(u8, obj_name, "toolhead")) return &.{ "print_time", "estimated_print_time", "stalls" };
    if (eq(u8, obj_name, "system_stats")) return &.{ "sysload", "cputime", "memavail" };
    if (eq(u8, obj_name, "print_stats")) return &.{ "state", "filename", "total_duration", "print_duration", "filament_used" };
    if (eq(u8, obj_name, "virtual_sdcard")) return &.{ "progress", "is_active" };
    if (eq(u8, obj_name, "gcode_move")) return &.{ "speed_factor", "extrude_factor" };
    if (eq(u8, p, "mcu")) return &.{"last_stats"};
    if (isHeater(obj_name)) return &.{ "temperature", "target", "power" };
    if (eq(u8, p, "temperature_sensor")) return &.{"temperature"};
    if (eq(u8, p, "temperature_fan")) return &.{ "temperature", "target", "speed" };
    if (eq(u8, obj_name, "fan") or eq(u8, p, "heater_fan") or eq(u8, p, "controller_fan") or eq(u8, p, "fan_generic"))
        return &.{ "speed", "rpm" };
    if (eq(u8, p, "output_pin")) return &.{"value"};
    if (std.mem.startsWith(u8, p, "tmc")) return &.{"drv_status"};
    if (eq(u8, p, "filament_switch_sensor") or eq(u8, p, "filament_motion_sensor")) return &.{ "filament_detected", "enabled" };
    if (eq(u8, obj_name, "phase_correction")) return &.{ "enabled", "active", "link" };
    if (eq(u8, obj_name, "bed_mesh")) return &.{"probed_matrix"};
    if (eq(u8, obj_name, "load_cell_probe")) return &.{"last_z_result"};
    return null;
}

fn isHeater(obj_name: []const u8) bool {
    if (std.mem.eql(u8, obj_name, "heater_bed")) return true;
    if (std.mem.eql(u8, prefixOf(obj_name), "heater_generic")) return true;
    if (!std.mem.startsWith(u8, obj_name, "extruder")) return false;
    for (obj_name["extruder".len..]) |ch| if (!std.ascii.isDigit(ch)) return false;
    return true;
}

fn appendJsonString(a: Allocator, b: *std.ArrayList(u8), s: []const u8) !void {
    try b.append(a, '"');
    for (s) |ch| switch (ch) {
        '"' => try b.appendSlice(a, "\\\""),
        '\\' => try b.appendSlice(a, "\\\\"),
        0...0x1f => try b.print(a, "\\u{x:0>4}", .{ch}),
        else => try b.append(a, ch),
    };
    try b.append(a, '"');
}

pub fn buildQuery(a: Allocator, objects: []const J) ![]u8 {
    var b: std.ArrayList(u8) = .empty;
    try b.appendSlice(a, "{\"id\":2,\"method\":\"objects/query\",\"params\":{\"objects\":{");
    var first = true;
    for (objects) |o| {
        if (o != .string) continue;
        const attrs = attributesFor(o.string) orelse continue;
        if (!first) try b.append(a, ',');
        first = false;
        try appendJsonString(a, &b, o.string);
        try b.appendSlice(a, ":[");
        for (attrs, 0..) |at, i| {
            if (i > 0) try b.append(a, ',');
            try appendJsonString(a, &b, at);
        }
        try b.append(a, ']');
    }
    try b.appendSlice(a, "}}}\x03");
    return b.items;
}

const KlipperError = error{ Connect, Timeout, Closed, BadReply, OutOfMemory };

const Conn = struct {
    fd: c.fd_t,
    deadline_ms: i64,
    buf: std.ArrayList(u8) = .empty,

    fn sendAll(self: *Conn, data: []const u8) KlipperError!void {
        var rest = data;
        while (rest.len > 0) {
            const n = c.send(self.fd, rest.ptr, rest.len, c.MSG.NOSIGNAL);
            if (n <= 0) return error.Closed;
            rest = rest[@intCast(n)..];
        }
    }

    /// The next message (up to the 0x03 that ends it), parsed.
    fn receive(self: *Conn, a: Allocator) KlipperError!J {
        while (true) {
            if (std.mem.indexOfScalar(u8, self.buf.items, 0x03)) |end| {
                const msg = try a.dupe(u8, self.buf.items[0..end]);
                const rest = self.buf.items[end + 1 ..];
                std.mem.copyForwards(u8, self.buf.items[0..rest.len], rest);
                self.buf.items.len = rest.len;
                return std.json.parseFromSliceLeaky(J, a, msg, .{}) catch error.BadReply;
            }
            const left = self.deadline_ms - nowMs();
            if (left <= 0) return error.Timeout;
            var pfd = [1]c.pollfd{.{ .fd = self.fd, .events = c.POLL.IN, .revents = 0 }};
            const r = c.poll(&pfd, 1, @intCast(left));
            if (r == 0) return error.Timeout;
            if (r < 0) continue;
            var chunk: [16384]u8 = undefined;
            const n = c.read(self.fd, &chunk, chunk.len);
            if (n <= 0) return error.Closed;
            try self.buf.appendSlice(a, chunk[0..@intCast(n)]);
        }
    }

    /// The reply with this id; other messages (none are expected: nothing
    /// is subscribed) are skipped.
    fn reply(self: *Conn, a: Allocator, id: i64) KlipperError!J {
        while (true) {
            const m = try self.receive(a);
            const mid = jget(m, "id") orelse continue;
            if (mid != .integer or mid.integer != id) continue;
            if (jget(m, "error") != null) return error.BadReply;
            return jget(m, "result") orelse error.BadReply;
        }
    }
};

fn nowMs() i64 {
    var ts: c.timespec = undefined;
    _ = c.clock_gettime(c.CLOCK.MONOTONIC, &ts);
    return @as(i64, ts.sec) * 1000 + @divTrunc(@as(i64, ts.nsec), 1_000_000);
}

fn connectUnix(path: []const u8, timeout_ms: i64) KlipperError!Conn {
    var addr: c.sockaddr.un = .{ .path = undefined };
    @memset(&addr.path, 0);
    if (path.len >= addr.path.len) return error.Connect;
    @memcpy(addr.path[0..path.len], path);
    const fd = c.socket(c.AF.UNIX, c.SOCK.STREAM, 0);
    if (fd < 0) return error.Connect;
    if (c.connect(fd, @ptrCast(&addr), @sizeOf(c.sockaddr.un)) != 0) {
        _ = c.close(fd);
        return error.Connect;
    }
    return .{ .fd = fd, .deadline_ms = nowMs() + timeout_ms };
}

/// objects/list, then objects/query of the exported ones: the status dict
fn queryKlipper(a: Allocator, path: []const u8, timeout_ms: i64) KlipperError!J {
    var conn = try connectUnix(path, timeout_ms);
    defer _ = c.close(conn.fd);
    try conn.sendAll("{\"id\":1,\"method\":\"objects/list\",\"params\":{}}\x03");
    const list = try conn.reply(a, 1);
    const objects = jget(list, "objects") orelse return error.BadReply;
    if (objects != .array) return error.BadReply;
    try conn.sendAll(try buildQuery(a, objects.array.items));
    const res = try conn.reply(a, 2);
    return jget(res, "status") orelse error.BadReply;
}

const Moonraker = struct { safety: ?J = null, totals: ?J = null };

/// Moonraker's socket speaks the same framing. A part it does not have (the
/// supervisor or the history switched off) is null, not a failure.
fn queryMoonraker(a: Allocator, path: []const u8, timeout_ms: i64) KlipperError!Moonraker {
    var conn = try connectUnix(path, timeout_ms);
    defer _ = c.close(conn.fd);
    var out: Moonraker = .{};
    try conn.sendAll("{\"jsonrpc\":\"2.0\",\"id\":1,\"method\":\"server.k1os.safety\"}\x03");
    out.safety = conn.reply(a, 1) catch |e| if (e == error.BadReply) null else return e;
    try conn.sendAll("{\"jsonrpc\":\"2.0\",\"id\":2,\"method\":\"server.history.totals\"}\x03");
    out.totals = conn.reply(a, 2) catch |e| if (e == error.BadReply) null else return e;
    return out;
}

pub fn moonrakerMetrics(o: *Out, m: Moonraker) !void {
    if (m.safety) |s| {
        if (jnum(jget(s, "enabled"))) |x| try o.gauge("datel_safety_enabled", "The temperature supervisor is on", &.{}, x);
        // every level has a series, so that an alert can wait for a 1
        if (jget(s, "alert_level")) |l| if (l == .string) {
            for ([_][]const u8{ "ok", "warning", "critical" }) |n|
                try o.gauge("datel_safety_level", "Highest level among the supervisor's alerts, 1 for the current one", &.{L("level", n)}, if (std.mem.eql(u8, n, l.string)) 1 else 0);
        };
        if (jget(s, "alerts")) |l| if (l == .array)
            try o.gauge("datel_safety_alerts", "Alerts the supervisor has now", &.{}, @floatFromInt(l.array.items.len));
        if (jnum(jget(s, "latched"))) |x| try o.gauge("datel_safety_latched", "The supervisor acted and waits for an acknowledgement", &.{}, x);
        if (jnum(jget(s, "action_count"))) |x| try o.counter("datel_safety_actions_total", "Times the supervisor acted (heaters off or a stop) since Moonraker started", &.{}, x);
    }
    if (m.totals) |r| if (jget(r, "job_totals")) |t| {
        // gauges: deleting jobs from the history lowers them
        if (jnum(jget(t, "total_jobs"))) |x| try o.gauge("klipper_history_jobs", "Jobs in the history", &.{}, x);
        if (jnum(jget(t, "total_time"))) |x| try o.gauge("klipper_history_seconds", "Duration of all jobs in the history", &.{}, x);
        if (jnum(jget(t, "total_print_time"))) |x| try o.gauge("klipper_history_print_seconds", "Time spent printing in all jobs of the history", &.{}, x);
        if (jnum(jget(t, "total_filament_used"))) |x| try o.gauge("klipper_history_filament_meters", "Filament used by all jobs in the history", &.{}, x / 1000);
    };
}

// mcu last_stats: names and types of the known keys; any other number is
// exported as a gauge under its own name
const McuStat = struct { key: []const u8, name: []const u8, kind: Kind, help: []const u8 };
const mcu_stats = [_]McuStat{
    .{ .key = "bytes_write", .name = "klipper_mcu_bytes_write_total", .kind = .counter, .help = "Bytes sent to the MCU" },
    .{ .key = "bytes_read", .name = "klipper_mcu_bytes_read_total", .kind = .counter, .help = "Bytes received from the MCU" },
    .{ .key = "bytes_retransmit", .name = "klipper_mcu_bytes_retransmit_total", .kind = .counter, .help = "Bytes sent to the MCU again" },
    .{ .key = "bytes_invalid", .name = "klipper_mcu_bytes_invalid_total", .kind = .counter, .help = "Invalid bytes received from the MCU" },
    .{ .key = "srtt", .name = "klipper_mcu_srtt_seconds", .kind = .gauge, .help = "Smoothed round-trip time to the MCU" },
    .{ .key = "rttvar", .name = "klipper_mcu_rttvar_seconds", .kind = .gauge, .help = "Round-trip time variance" },
    .{ .key = "rto", .name = "klipper_mcu_rto_seconds", .kind = .gauge, .help = "Retransmit timeout" },
    .{ .key = "ready_bytes", .name = "klipper_mcu_ready_bytes", .kind = .gauge, .help = "Bytes ready to send to the MCU" },
    .{ .key = "upcoming_bytes", .name = "klipper_mcu_upcoming_bytes", .kind = .gauge, .help = "Bytes queued for later sending" },
    .{ .key = "freq", .name = "klipper_mcu_clock_hertz", .kind = .gauge, .help = "Measured MCU clock frequency" },
    .{ .key = "mcu_awake", .name = "klipper_mcu_awake_ratio", .kind = .gauge, .help = "Share of time the MCU was awake (Klipper's mcu_awake)" },
    .{ .key = "mcu_task_avg", .name = "klipper_mcu_task_avg_seconds", .kind = .gauge, .help = "Average MCU task time" },
    .{ .key = "mcu_task_stddev", .name = "klipper_mcu_task_stddev_seconds", .kind = .gauge, .help = "Standard deviation of the MCU task time" },
};
// sequence numbers, not quantities
const mcu_skipped = [_][]const u8{ "send_seq", "receive_seq", "retransmit_seq" };

// TMC driver flags that are always exported (0 when absent), so that an
// alert sees them before they first appear
const tmc_flags = [_][]const u8{ "ot", "otpw", "s2ga", "s2gb", "s2vsa", "s2vsb", "ola", "olb" };

pub fn klipperMetrics(o: *Out, status: J) !void {
    if (status != .object) return;
    var it = status.object.iterator();
    while (it.next()) |e| {
        const name = e.key_ptr.*;
        const v = e.value_ptr.*;
        const inst = instanceName(name);
        const p = prefixOf(name);
        const eq = std.mem.eql;
        if (eq(u8, name, "webhooks")) {
            if (jget(v, "state")) |s| if (s == .string)
                try o.gauge("klipper_state", "Klipper's state (ready, startup, shutdown, error), 1 for the current one", &.{L("state", s.string)}, 1);
        } else if (eq(u8, name, "toolhead")) {
            const pt = jnum(jget(v, "print_time"));
            const ept = jnum(jget(v, "estimated_print_time"));
            if (pt) |x| try o.gauge("klipper_toolhead_print_time_seconds", "Print time of the last planned move", &.{}, x);
            if (ept) |x| try o.gauge("klipper_toolhead_estimated_print_time_seconds", "The MCU clock's present print time", &.{}, x);
            if (pt != null and ept != null)
                try o.gauge("klipper_toolhead_lead_seconds", "How far ahead of the MCU clock moves are planned (print_time - estimated_print_time; negative when idle)", &.{}, pt.? - ept.?);
            if (jnum(jget(v, "stalls"))) |x| try o.counter("klipper_toolhead_stalls_total", "Times the toolhead ran out of planned moves while printing", &.{}, x);
        } else if (eq(u8, name, "system_stats")) {
            if (jnum(jget(v, "sysload"))) |x| try o.gauge("klipper_host_sysload", "Load average as Klipper reports it", &.{}, x);
            if (jnum(jget(v, "cputime"))) |x| try o.counter("klipper_host_cpu_seconds_total", "CPU time of the Klipper host process", &.{}, x);
            if (jnum(jget(v, "memavail"))) |x| try o.gauge("klipper_host_memavail_bytes", "Available memory as Klipper reports it", &.{}, x * 1024);
        } else if (eq(u8, name, "print_stats")) {
            if (jget(v, "state")) |s| if (s == .string)
                try o.gauge("klipper_print_state", "Print state (standby, printing, paused, complete, cancelled, error), 1 for the current one", &.{L("state", s.string)}, 1);
            // no file after a cancel or a restart: no series (an empty label
            // would be dropped and leave a second series without it)
            if (jget(v, "filename")) |s| if (s == .string and s.string.len > 0)
                try o.gauge("klipper_print_info", "The file being (or last) printed", &.{L("filename", s.string)}, 1);
            if (jnum(jget(v, "total_duration"))) |x| try o.gauge("klipper_print_total_duration_seconds", "Time since the print started", &.{}, x);
            if (jnum(jget(v, "print_duration"))) |x| try o.gauge("klipper_print_duration_seconds", "Time spent printing (without pauses and heating)", &.{}, x);
            if (jnum(jget(v, "filament_used"))) |x| try o.gauge("klipper_print_filament_used_meters", "Filament used by the print", &.{}, x / 1000);
        } else if (eq(u8, name, "virtual_sdcard")) {
            if (jnum(jget(v, "progress"))) |x| try o.gauge("klipper_print_progress_ratio", "File position as a share of its size", &.{}, x);
        } else if (eq(u8, name, "gcode_move")) {
            if (jnum(jget(v, "speed_factor"))) |x| try o.gauge("klipper_speed_factor", "Speed factor (M220)", &.{}, x);
            if (jnum(jget(v, "extrude_factor"))) |x| try o.gauge("klipper_extrude_factor", "Extrude factor (M221)", &.{}, x);
        } else if (eq(u8, p, "mcu")) {
            const ls = jget(v, "last_stats") orelse continue;
            if (ls != .object) continue;
            var si = ls.object.iterator();
            stat: while (si.next()) |se| {
                const k = se.key_ptr.*;
                const x = jnum(se.value_ptr.*) orelse continue;
                for (mcu_skipped) |s| if (eq(u8, s, k)) continue :stat;
                for (mcu_stats) |ms| if (eq(u8, ms.key, k)) {
                    try o.add(ms.name, ms.kind, ms.help, &.{L("mcu", inst)}, x);
                    continue :stat;
                };
                const n = try std.fmt.allocPrint(o.a, "klipper_mcu_{s}", .{try sanitize(o.a, k)});
                try o.gauge(n, "MCU statistic as Klipper reports it", &.{L("mcu", inst)}, x);
            }
        } else if (isHeater(name)) {
            const l = &.{L("heater", inst)};
            if (jnum(jget(v, "temperature"))) |x| try o.gauge("klipper_heater_temperature_celsius", "Heater temperature", l, x);
            if (jnum(jget(v, "target"))) |x| try o.gauge("klipper_heater_target_celsius", "Heater target temperature", l, x);
            if (jnum(jget(v, "power"))) |x| try o.gauge("klipper_heater_power_ratio", "Heater PWM duty", l, x);
        } else if (eq(u8, p, "temperature_sensor") or eq(u8, p, "temperature_fan")) {
            const l = &.{L("sensor", inst)};
            if (jnum(jget(v, "temperature"))) |x| try o.gauge("klipper_temperature_celsius", "Temperature sensor reading", l, x);
            if (jnum(jget(v, "target"))) |x| try o.gauge("klipper_temperature_target_celsius", "Temperature fan target", l, x);
            if (jnum(jget(v, "speed"))) |x| try o.gauge("klipper_fan_speed_ratio", "Fan speed", &.{L("fan", inst)}, x);
        } else if (eq(u8, name, "fan") or eq(u8, p, "heater_fan") or eq(u8, p, "controller_fan") or eq(u8, p, "fan_generic")) {
            const l = &.{L("fan", inst)};
            if (jnum(jget(v, "speed"))) |x| try o.gauge("klipper_fan_speed_ratio", "Fan speed", l, x);
            if (jnum(jget(v, "rpm"))) |x| try o.gauge("klipper_fan_rpm", "Fan tachometer reading", l, x);
        } else if (eq(u8, p, "output_pin")) {
            if (jnum(jget(v, "value"))) |x| try o.gauge("klipper_output_pin_value", "Output pin value", &.{L("pin", inst)}, x);
        } else if (std.mem.startsWith(u8, p, "tmc")) {
            const ds = jget(v, "drv_status") orelse continue;
            if (ds != .object) continue;
            const help = "TMC driver status field (DRV_STATUS); flags are 1 when set";
            for (tmc_flags) |f| {
                const x = jnum(ds.object.get(f)) orelse 0;
                try o.gauge("klipper_tmc_drv_status", help, &.{ L("stepper", inst), L("field", f) }, x);
            }
            var di = ds.object.iterator();
            field: while (di.next()) |de| {
                for (tmc_flags) |f| if (eq(u8, f, de.key_ptr.*)) continue :field;
                const x = jnum(de.value_ptr.*) orelse continue;
                try o.gauge("klipper_tmc_drv_status", help, &.{ L("stepper", inst), L("field", de.key_ptr.*) }, x);
            }
        } else if (eq(u8, p, "filament_switch_sensor") or eq(u8, p, "filament_motion_sensor")) {
            if (jnum(jget(v, "filament_detected"))) |x| try o.gauge("klipper_filament_detected", "Filament sensor sees filament", &.{L("sensor", inst)}, x);
        } else if (eq(u8, name, "phase_correction")) {
            try phaseCorrection(o, v);
        } else if (eq(u8, name, "bed_mesh")) {
            try bedMesh(o, v);
        } else if (eq(u8, name, "load_cell_probe")) {
            if (jnum(jget(v, "last_z_result"))) |x| try o.gauge("klipper_probe_last_z_millimeters", "Z of the last probe", &.{}, x);
        }
    }
}

fn phaseCorrection(o: *Out, v: J) !void {
    if (jnum(jget(v, "enabled"))) |x| try o.gauge("klipper_phase_correction_enabled", "Motor phase correction is on", &.{}, x);
    if (jget(v, "active")) |act| if (act == .object) {
        var it = act.object.iterator();
        while (it.next()) |e| {
            const x = jnum(e.value_ptr.*) orelse continue;
            try o.gauge("klipper_phase_correction_active", "The stepper's moves are corrected", &.{L("stepper", e.key_ptr.*)}, x);
        }
    };
    const link = jget(v, "link") orelse return;
    if (link != .object) return;
    var it = link.object.iterator();
    while (it.next()) |e| {
        const l = &.{L("mcu", e.key_ptr.*)};
        const d = e.value_ptr.*;
        if (jnum(jget(d, "rate_kbs"))) |x| try o.gauge("klipper_phase_correction_link_bytes_per_second", "Step data sent to the MCU", l, x * 1000);
        if (jnum(jget(d, "budget_kbs"))) |x| try o.gauge("klipper_phase_correction_link_budget_bytes_per_second", "Step data the link may carry before the correction gets coarser", l, x * 1000);
        if (jnum(jget(d, "error_us"))) |x| try o.gauge("klipper_phase_correction_step_error_seconds", "Step time error allowed now", l, x / 1e6);
        if (jnum(jget(d, "holding"))) |x| try o.gauge("klipper_phase_correction_holding", "The correction is held coarser because of the link", l, x);
    }
}

/// The mesh in use: nothing without one (an empty matrix)
fn bedMesh(o: *Out, v: J) !void {
    const m = jget(v, "probed_matrix") orelse return;
    if (m != .array) return;
    var lo: f64 = std.math.inf(f64);
    var hi: f64 = -std.math.inf(f64);
    for (m.array.items) |row| {
        if (row != .array) continue;
        for (row.array.items) |z| {
            const x = jnum(z) orelse continue;
            lo = @min(lo, x);
            hi = @max(hi, x);
        }
    }
    if (lo > hi) return;
    try o.gauge("klipper_bed_mesh_min_millimeters", "Lowest point of the bed mesh in use", &.{}, lo);
    try o.gauge("klipper_bed_mesh_max_millimeters", "Highest point of the bed mesh in use", &.{}, hi);
}

// ---- system (/proc) --------------------------------------------------------

pub fn loadavg(o: *Out, text: []const u8) !void {
    var it = std.mem.tokenizeScalar(u8, text, ' ');
    const names = [_][]const u8{ "datel_load1", "datel_load5", "datel_load15" };
    for (names) |n| {
        const x = parseNum(it.next() orelse return) orelse return;
        try o.gauge(n, "Load average", &.{}, x);
    }
}

pub fn meminfo(o: *Out, text: []const u8) !void {
    const keys = [_][2][]const u8{
        .{ "MemTotal", "datel_memory_total_bytes" },
        .{ "MemFree", "datel_memory_free_bytes" },
        .{ "MemAvailable", "datel_memory_available_bytes" },
        .{ "Buffers", "datel_memory_buffers_bytes" },
        .{ "Cached", "datel_memory_cached_bytes" },
        .{ "Shmem", "datel_memory_shmem_bytes" },
        .{ "SwapTotal", "datel_memory_swap_total_bytes" },
        .{ "SwapFree", "datel_memory_swap_free_bytes" },
    };
    var lines = std.mem.tokenizeScalar(u8, text, '\n');
    while (lines.next()) |line| {
        const colon = std.mem.indexOfScalar(u8, line, ':') orelse continue;
        const k = line[0..colon];
        for (keys) |kv| if (std.mem.eql(u8, kv[0], k)) {
            var f = std.mem.tokenizeScalar(u8, line[colon + 1 ..], ' ');
            const x = parseNum(f.next() orelse break) orelse break;
            try o.gauge(kv[1], "/proc/meminfo", &.{}, x * 1024);
            break;
        };
    }
}

/// Out of memory kills since boot
pub fn vmstat(o: *Out, text: []const u8) !void {
    var lines = std.mem.tokenizeScalar(u8, text, '\n');
    while (lines.next()) |line| {
        if (!std.mem.startsWith(u8, line, "oom_kill ")) continue;
        const x = parseNum(line["oom_kill ".len..]) orelse return;
        return o.counter("datel_oom_kills_total", "Processes killed for lack of memory", &.{}, x);
    }
}

pub fn pressure(o: *Out, resource: []const u8, text: []const u8) !void {
    var lines = std.mem.tokenizeScalar(u8, text, '\n');
    while (lines.next()) |line| {
        var f = std.mem.tokenizeScalar(u8, line, ' ');
        const kind = f.next() orelse continue;
        while (f.next()) |kv| {
            if (!std.mem.startsWith(u8, kv, "total=")) continue;
            const us = parseNum(kv["total=".len..]) orelse continue;
            try o.counter("datel_pressure_stalled_seconds_total", "Time some (or all, kind=full) tasks waited for the resource (PSI)", &.{ L("resource", resource), L("kind", kind) }, us / 1e6);
        }
    }
}

pub fn procStat(o: *Out, text: []const u8) !void {
    const modes = [_][]const u8{ "user", "nice", "system", "idle", "iowait", "irq", "softirq", "steal" };
    var lines = std.mem.tokenizeScalar(u8, text, '\n');
    while (lines.next()) |line| {
        var f = std.mem.tokenizeScalar(u8, line, ' ');
        const first = f.next() orelse continue;
        if (std.mem.startsWith(u8, first, "cpu") and first.len > 3) {
            const cpu = first[3..];
            for (modes) |m| {
                const x = parseNum(f.next() orelse break) orelse break;
                // USER_HZ is 100 on Linux
                try o.counter("datel_cpu_seconds_total", "CPU time by mode", &.{ L("cpu", cpu), L("mode", m) }, x / 100);
            }
        } else if (std.mem.eql(u8, first, "intr")) {
            if (parseNum(f.next() orelse continue)) |x| try o.counter("datel_interrupts_total", "Interrupts served", &.{}, x);
        } else if (std.mem.eql(u8, first, "ctxt")) {
            if (parseNum(f.next() orelse continue)) |x| try o.counter("datel_context_switches_total", "Context switches", &.{}, x);
        } else if (std.mem.eql(u8, first, "procs_running")) {
            if (parseNum(f.next() orelse continue)) |x| try o.gauge("datel_procs_running", "Runnable tasks", &.{}, x);
        } else if (std.mem.eql(u8, first, "procs_blocked")) {
            if (parseNum(f.next() orelse continue)) |x| try o.gauge("datel_procs_blocked", "Tasks waiting for I/O", &.{}, x);
        }
    }
}

pub fn netDev(o: *Out, text: []const u8) !void {
    const fields = [_]?struct { []const u8, []const u8 }{
        .{ "datel_network_receive_bytes_total", "Bytes received" },
        .{ "datel_network_receive_packets_total", "Packets received" },
        .{ "datel_network_receive_errors_total", "Receive errors" },
        .{ "datel_network_receive_drop_total", "Received packets dropped" },
        null,
        null,
        null,
        null,
        .{ "datel_network_transmit_bytes_total", "Bytes sent" },
        .{ "datel_network_transmit_packets_total", "Packets sent" },
        .{ "datel_network_transmit_errors_total", "Transmit errors" },
        .{ "datel_network_transmit_drop_total", "Packets dropped before sending" },
    };
    var lines = std.mem.tokenizeScalar(u8, text, '\n');
    while (lines.next()) |line| {
        const colon = std.mem.indexOfScalar(u8, line, ':') orelse continue;
        const dev = std.mem.trim(u8, line[0..colon], " ");
        if (std.mem.eql(u8, dev, "lo")) continue;
        var f = std.mem.tokenizeScalar(u8, line[colon + 1 ..], ' ');
        for (fields) |fd| {
            const x = parseNum(f.next() orelse break) orelse break;
            const d = fd orelse continue;
            try o.counter(d[0], d[1], &.{L("device", dev)}, x);
        }
    }
}

/// /proc/net/wireless: "wlan0: 0000   58.  -52.  -256 ..."
pub fn wireless(o: *Out, text: []const u8) !void {
    var lines = std.mem.tokenizeScalar(u8, text, '\n');
    while (lines.next()) |line| {
        const colon = std.mem.indexOfScalar(u8, line, ':') orelse continue;
        const dev = std.mem.trim(u8, line[0..colon], " ");
        if (dev.len == 0 or std.mem.indexOfScalar(u8, dev, ' ') != null or std.mem.indexOfScalar(u8, dev, '|') != null) continue;
        var f = std.mem.tokenizeScalar(u8, line[colon + 1 ..], ' ');
        _ = f.next() orelse continue; // status
        const link = parseNum(f.next() orelse continue) orelse continue;
        const level = parseNum(f.next() orelse continue) orelse continue;
        try o.gauge("datel_wifi_link_quality", "Wi-Fi link quality (/proc/net/wireless)", &.{L("device", dev)}, link);
        try o.gauge("datel_wifi_signal_dbm", "Wi-Fi signal level", &.{L("device", dev)}, level);
    }
}

fn isWholeDisk(name: []const u8) bool {
    if (std.mem.startsWith(u8, name, "mmcblk")) {
        for (name["mmcblk".len..]) |ch| if (!std.ascii.isDigit(ch)) return false;
        return name.len > "mmcblk".len;
    }
    if (std.mem.startsWith(u8, name, "sd") and name.len == 3) return true;
    return false;
}

pub fn diskstats(o: *Out, text: []const u8) !void {
    var lines = std.mem.tokenizeScalar(u8, text, '\n');
    while (lines.next()) |line| {
        var f = std.mem.tokenizeScalar(u8, line, ' ');
        _ = f.next() orelse continue;
        _ = f.next() orelse continue;
        const dev = f.next() orelse continue;
        if (!isWholeDisk(dev)) continue;
        var v: [11]f64 = undefined;
        var n: usize = 0;
        while (n < v.len) : (n += 1) v[n] = parseNum(f.next() orelse break) orelse break;
        if (n < v.len) continue;
        const l = &.{L("device", dev)};
        try o.counter("datel_disk_reads_completed_total", "Reads completed", l, v[0]);
        try o.counter("datel_disk_read_bytes_total", "Bytes read", l, v[2] * 512);
        try o.counter("datel_disk_read_time_seconds_total", "Time spent reading", l, v[3] / 1000);
        try o.counter("datel_disk_writes_completed_total", "Writes completed", l, v[4]);
        try o.counter("datel_disk_written_bytes_total", "Bytes written", l, v[6] * 512);
        try o.counter("datel_disk_write_time_seconds_total", "Time spent writing", l, v[7] / 1000);
        try o.gauge("datel_disk_io_now", "I/Os in progress", l, v[8]);
        try o.counter("datel_disk_io_time_seconds_total", "Time the device was busy", l, v[9] / 1000);
        try o.counter("datel_disk_io_time_weighted_seconds_total", "Busy time weighted by I/Os in progress", l, v[10] / 1000);
    }
}

pub fn osRelease(o: *Out, text: []const u8) !void {
    var version: []const u8 = "";
    var build: []const u8 = "";
    var lines = std.mem.tokenizeScalar(u8, text, '\n');
    while (lines.next()) |line| {
        const eqi = std.mem.indexOfScalar(u8, line, '=') orelse continue;
        const val = std.mem.trim(u8, line[eqi + 1 ..], "\"");
        if (std.mem.eql(u8, line[0..eqi], "VERSION_ID")) version = val;
        if (std.mem.eql(u8, line[0..eqi], "BUILD_ID")) build = val;
    }
    try o.gauge("datel_os_info", "Datel OS version (/etc/os-release)", &.{ L("version", version), L("build", build) }, 1);
}

const Proc = struct { rss: f64 = 0, cpu: f64 = 0, count: f64 = 0, start: f64 = std.math.inf(f64) };

/// One /proc/<pid>/stat line: comm, CPU time, start after boot, resident pages
pub fn parsePidStat(text: []const u8) ?struct { comm: []const u8, cpu_ticks: f64, start_ticks: f64, rss_pages: f64 } {
    const open = std.mem.indexOfScalar(u8, text, '(') orelse return null;
    const close = std.mem.lastIndexOfScalar(u8, text, ')') orelse return null;
    if (close < open) return null;
    var f = std.mem.tokenizeScalar(u8, text[close + 1 ..], ' ');
    // fields from 3 (state); utime is 14, stime 15, starttime 22, rss 24
    var i: usize = 3;
    var ut: f64 = 0;
    var st: f64 = 0;
    var start: f64 = 0;
    while (f.next()) |t| : (i += 1) {
        if (i == 14) ut = parseNum(t) orelse return null;
        if (i == 15) st = parseNum(t) orelse return null;
        if (i == 22) start = parseNum(t) orelse return null;
        if (i == 24) return .{ .comm = text[open + 1 .. close], .cpu_ticks = ut + st, .start_ticks = start, .rss_pages = parseNum(t) orelse return null };
    }
    return null;
}

/// Processes by name, those holding at least 2 MiB (kernel threads hold
/// none; short shell scripts would only add series that come and go)
fn processes(o: *Out, a: Allocator) !void {
    if (!is_linux) return;
    const linux = std.os.linux;
    const fd = c.open("/proc", .{ .ACCMODE = .RDONLY, .DIRECTORY = true });
    if (fd < 0) return;
    defer _ = c.close(fd);
    const page: f64 = @floatFromInt(std.heap.pageSize());
    var by_name: std.StringArrayHashMapUnmanaged(Proc) = .empty;
    var buf: [8192]u8 align(8) = undefined;
    while (true) {
        const rc = linux.getdents64(fd, &buf, buf.len);
        if (linux.errno(rc) != .SUCCESS or rc == 0) break;
        var off: usize = 0;
        while (off < rc) {
            const reclen = std.mem.readInt(u16, buf[off + 16 ..][0..2], .little);
            const name = std.mem.sliceTo(buf[off + 19 .. off + reclen], 0);
            off += reclen;
            if (name.len == 0 or !std.ascii.isDigit(name[0])) continue;
            const path = try std.fmt.allocPrint(a, "/proc/{s}/stat", .{name});
            const text = readFile(a, path) orelse continue;
            const st = parsePidStat(text) orelse continue;
            const rss = st.rss_pages * page;
            if (rss < 2 << 20) continue;
            const gop = try by_name.getOrPut(a, st.comm);
            if (!gop.found_existing) gop.value_ptr.* = .{};
            gop.value_ptr.rss += rss;
            gop.value_ptr.cpu += st.cpu_ticks / 100;
            gop.value_ptr.count += 1;
            gop.value_ptr.start = @min(gop.value_ptr.start, st.start_ticks / 100);
        }
    }
    var it = by_name.iterator();
    while (it.next()) |e| {
        const l = &.{L("name", e.key_ptr.*)};
        try o.gauge("datel_process_resident_bytes", "Resident memory of the processes with this name", l, e.value_ptr.rss);
        try o.counter("datel_process_cpu_seconds_total", "CPU time of the processes with this name", l, e.value_ptr.cpu);
        try o.gauge("datel_processes", "Processes with this name", l, e.value_ptr.count);
        // changes() of this counts a service's restarts
        try o.gauge("datel_process_start_seconds", "When the oldest process with this name started, in seconds after boot", l, e.value_ptr.start);
    }
}

// musl's struct statvfs up to f_bavail (fsblkcnt_t is 64-bit there), the
// rest as room
const Statvfs = extern struct {
    bsize: c_ulong,
    frsize: c_ulong,
    blocks: u64,
    bfree: u64,
    bavail: u64,
    rest: [96]u8,
};
extern "c" fn statvfs(path: [*:0]const u8, buf: *Statvfs) c_int;

fn filesystems(o: *Out) !void {
    if (!is_linux) return;
    const mounts = [_][:0]const u8{ "/", "/usr/data", "/run", "/tmp" };
    for (mounts) |m| {
        var s: Statvfs = undefined;
        if (statvfs(m, &s) != 0) continue;
        const fr: f64 = @floatFromInt(if (s.frsize != 0) s.frsize else s.bsize);
        const l = &.{L("mountpoint", m)};
        try o.gauge("datel_filesystem_size_bytes", "File system size", l, @as(f64, @floatFromInt(s.blocks)) * fr);
        try o.gauge("datel_filesystem_free_bytes", "Free space", l, @as(f64, @floatFromInt(s.bfree)) * fr);
        try o.gauge("datel_filesystem_avail_bytes", "Space available to unprivileged users", l, @as(f64, @floatFromInt(s.bavail)) * fr);
    }
}

pub fn scrape(a: Allocator, api_path: []const u8, moonraker_path: []const u8) ![]u8 {
    var o: Out = .{ .a = a };
    const t0 = nowMs();
    if (queryKlipper(a, api_path, 3000)) |status| {
        try o.gauge("klipper_up", "1 when zklippy's API socket answered", &.{}, 1);
        try klipperMetrics(&o, status);
    } else |e| {
        try o.gauge("klipper_up", "1 when zklippy's API socket answered", &.{}, 0);
        try o.gauge("klipper_query_error", "Why the API socket did not answer, 1 for the reason", &.{L("error", @errorName(e))}, 1);
    }
    try o.gauge("datel_metrics_klipper_query_seconds", "Time the API socket took to answer", &.{}, @as(f64, @floatFromInt(nowMs() - t0)) / 1000);

    const t1 = nowMs();
    if (queryMoonraker(a, moonraker_path, 1500)) |m| {
        try o.gauge("datel_moonraker_up", "1 when Moonraker's socket answered", &.{}, 1);
        try moonrakerMetrics(&o, m);
    } else |_| {
        try o.gauge("datel_moonraker_up", "1 when Moonraker's socket answered", &.{}, 0);
    }
    try o.gauge("datel_metrics_moonraker_query_seconds", "Time Moonraker's socket took to answer", &.{}, @as(f64, @floatFromInt(nowMs() - t1)) / 1000);

    if (readFile(a, "/proc/loadavg")) |t| try loadavg(&o, t);
    if (readFile(a, "/proc/meminfo")) |t| try meminfo(&o, t);
    if (readFile(a, "/proc/vmstat")) |t| try vmstat(&o, t);
    for ([_][]const u8{ "cpu", "memory", "io" }) |r| {
        const path = try std.fmt.allocPrint(a, "/proc/pressure/{s}", .{r});
        if (readFile(a, path)) |t| try pressure(&o, r, t);
    }
    if (readFile(a, "/proc/stat")) |t| try procStat(&o, t);
    if (readFile(a, "/proc/uptime")) |t| {
        var f = std.mem.tokenizeScalar(u8, t, ' ');
        if (parseNum(f.next() orelse "")) |x| try o.gauge("datel_uptime_seconds", "Time since boot", &.{}, x);
    }
    if (readFile(a, "/proc/net/dev")) |t| try netDev(&o, t);
    if (readFile(a, "/proc/net/wireless")) |t| try wireless(&o, t);
    if (readFile(a, "/proc/diskstats")) |t| try diskstats(&o, t);
    try filesystems(&o);
    try processes(&o, a);
    if (readFile(a, "/etc/os-release")) |t| try osRelease(&o, t);
    try o.gauge("datel_metrics_scrape_seconds", "Time this scrape took", &.{}, @as(f64, @floatFromInt(nowMs() - t0)) / 1000);
    return o.render();
}

// ---- HTTP ------------------------------------------------------------------

fn sendAll(fd: c.fd_t, data: []const u8) void {
    var rest = data;
    while (rest.len > 0) {
        const n = c.send(fd, rest.ptr, rest.len, c.MSG.NOSIGNAL);
        if (n <= 0) return;
        rest = rest[@intCast(n)..];
    }
}

fn respond(fd: c.fd_t, a: Allocator, status: []const u8, ctype: []const u8, body: []const u8) void {
    const head = std.fmt.allocPrint(a, "HTTP/1.1 {s}\r\nContent-Type: {s}\r\nContent-Length: {d}\r\nConnection: close\r\n\r\n", .{ status, ctype, body.len }) catch return;
    sendAll(fd, head);
    sendAll(fd, body);
}

fn serveOne(fd: c.fd_t, a: Allocator, api_path: []const u8, moonraker_path: []const u8) void {
    var req: [2048]u8 = undefined;
    var len: usize = 0;
    const deadline = nowMs() + 2000;
    while (std.mem.indexOf(u8, req[0..len], "\r\n\r\n") == null and len < req.len) {
        const left = deadline - nowMs();
        if (left <= 0) return;
        var pfd = [1]c.pollfd{.{ .fd = fd, .events = c.POLL.IN, .revents = 0 }};
        if (c.poll(&pfd, 1, @intCast(left)) <= 0) return;
        const n = c.read(fd, req[len..].ptr, req.len - len);
        if (n <= 0) return;
        len += @intCast(n);
    }
    var words = std.mem.tokenizeScalar(u8, req[0..len], ' ');
    const method = words.next() orelse return;
    const target = words.next() orelse return;
    if (!std.mem.eql(u8, method, "GET")) return respond(fd, a, "405 Method Not Allowed", "text/plain", "GET only\n");
    const path = target[0 .. std.mem.indexOfScalar(u8, target, '?') orelse target.len];
    if (std.mem.eql(u8, path, "/metrics")) {
        const body = scrape(a, api_path, moonraker_path) catch return respond(fd, a, "500 Internal Server Error", "text/plain", "scrape failed\n");
        return respond(fd, a, "200 OK", "text/plain; version=0.0.4; charset=utf-8", body);
    }
    if (std.mem.eql(u8, path, "/"))
        return respond(fd, a, "200 OK", "text/html", "<html><body><a href=\"/metrics\">metrics</a></body></html>\n");
    respond(fd, a, "404 Not Found", "text/plain", "not found\n");
}

fn listenTcp(port: u16) !c.fd_t {
    const fd = c.socket(c.AF.INET, c.SOCK.STREAM | c.SOCK.CLOEXEC, 0);
    if (fd < 0) return error.Socket;
    const one: c_int = 1;
    _ = c.setsockopt(fd, c.SOL.SOCKET, c.SO.REUSEADDR, &one, @sizeOf(c_int));
    var addr: c.sockaddr.in = .{ .port = std.mem.nativeToBig(u16, port), .addr = 0 };
    if (c.bind(fd, @ptrCast(&addr), @sizeOf(c.sockaddr.in)) != 0) return error.Bind;
    if (c.listen(fd, 8) != 0) return error.Listen;
    return fd;
}

fn writeStdout(data: []const u8) void {
    var rest = data;
    while (rest.len > 0) {
        const n = c.write(1, rest.ptr, rest.len);
        if (n <= 0) return;
        rest = rest[@intCast(n)..];
    }
}

pub fn main(init: std.process.Init.Minimal) !void {
    var arena_state = std.heap.ArenaAllocator.init(std.heap.c_allocator);
    defer arena_state.deinit();
    const argv = try init.args.toSlice(arena_state.allocator());
    var port: u16 = 9101;
    var api_path: []const u8 = "/tmp/klippy_uds";
    var moonraker_path: []const u8 = "/usr/data/k1os/printer_data/comms/moonraker.sock";
    var once = false;
    var i: usize = 1;
    while (i < argv.len) : (i += 1) {
        const arg = argv[i];
        if (std.mem.eql(u8, arg, "--once")) {
            once = true;
        } else if (std.mem.eql(u8, arg, "--port") and i + 1 < argv.len) {
            i += 1;
            port = try std.fmt.parseInt(u16, argv[i], 10);
        } else if (std.mem.eql(u8, arg, "--api") and i + 1 < argv.len) {
            i += 1;
            api_path = try arena_state.allocator().dupe(u8, argv[i]);
        } else if (std.mem.eql(u8, arg, "--moonraker") and i + 1 < argv.len) {
            i += 1;
            moonraker_path = try arena_state.allocator().dupe(u8, argv[i]);
        } else {
            writeStdout("usage: k1os-metrics [--port 9101] [--api /tmp/klippy_uds] [--moonraker <socket>] [--once]\n");
            std.process.exit(2);
        }
    }

    if (once) {
        var scrape_arena = std.heap.ArenaAllocator.init(std.heap.c_allocator);
        defer scrape_arena.deinit();
        writeStdout(try scrape(scrape_arena.allocator(), api_path, moonraker_path));
        return;
    }

    const sock = try listenTcp(port);
    var scrape_arena = std.heap.ArenaAllocator.init(std.heap.c_allocator);
    defer scrape_arena.deinit();
    while (true) {
        const fd = c.accept(sock, null, null);
        if (fd < 0) continue;
        serveOne(fd, scrape_arena.allocator(), api_path, moonraker_path);
        _ = c.close(fd);
        // keep what the largest scrape needed, give back the rest
        _ = scrape_arena.reset(.{ .retain_with_limit = 1 << 20 });
    }
}

// ---- tests -----------------------------------------------------------------

const testing = std.testing;

fn testOut(a: Allocator) Out {
    return .{ .a = a };
}

test "families group their samples and labels are escaped" {
    var arena = std.heap.ArenaAllocator.init(testing.allocator);
    defer arena.deinit();
    var o = testOut(arena.allocator());
    try o.gauge("a", "A", &.{L("x", "1")}, 1);
    try o.counter("b_total", "B", &.{}, 2.5);
    try o.gauge("a", "A", &.{L("x", "q\"\\\n")}, std.math.nan(f64));
    try testing.expectEqualStrings(
        "# HELP a A\n# TYPE a gauge\na{x=\"1\"} 1\na{x=\"q\\\"\\\\\\n\"} NaN\n" ++
            "# HELP b_total B\n# TYPE b_total counter\nb_total 2.5\n",
        try o.render(),
    );
}

test "query asks only for exported attributes" {
    var arena = std.heap.ArenaAllocator.init(testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const objs = [_]J{ .{ .string = "configfile" }, .{ .string = "mcu nozzle_mcu" }, .{ .string = "extruder" }, .{ .string = "gcode_macro M109" }, .{ .string = "heater_fan hotend_fan" } };
    try testing.expectEqualStrings(
        "{\"id\":2,\"method\":\"objects/query\",\"params\":{\"objects\":{\"mcu nozzle_mcu\":[\"last_stats\"],\"extruder\":[\"temperature\",\"target\",\"power\"],\"heater_fan hotend_fan\":[\"speed\",\"rpm\"]}}}\x03",
        try buildQuery(a, &objs),
    );
    try testing.expect(attributesFor("extruder_stepper x") == null);
    try testing.expect(attributesFor("extruder1") != null);
}

test "status from zklippy becomes metrics" {
    var arena = std.heap.ArenaAllocator.init(testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    // shaped as the printer answered on 2 Dec 2026
    const status = try std.json.parseFromSliceLeaky(J, a,
        \\{"mcu":{"last_stats":{"mcu_awake":0.006,"mcu_task_avg":9e-06,"bytes_retransmit":9,"send_seq":445125,"srtt":0.001,"freq":119997266,"adj":119990000.5}},
        \\ "toolhead":{"print_time":22013.5,"estimated_print_time":22012.25,"stalls":1},
        \\ "system_stats":{"sysload":0.515625,"cputime":517.14,"memavail":102320},
        \\ "print_stats":{"state":"printing","filename":"benchy.gcode","total_duration":383.6,"print_duration":0.0,"filament_used":0.0},
        \\ "webhooks":{"state":"ready"},
        \\ "tmc2209 stepper_x":{"drv_status":{"cs_actual":16,"stst":1,"otpw":1}},
        \\ "heater_bed":{"temperature":60.1,"target":60.0,"power":0.25},
        \\ "temperature_fan chamber_fan":{"temperature":31.0,"target":35.0,"speed":0.0},
        \\ "filament_switch_sensor filament_sensor":{"filament_detected":true,"enabled":true}}
    , .{});
    var o = testOut(a);
    try klipperMetrics(&o, status);
    const text = try o.render();
    const want = [_][]const u8{
        "klipper_mcu_awake_ratio{mcu=\"mcu\"} 0.006\n",
        "klipper_mcu_task_avg_seconds{mcu=\"mcu\"} 0.000009\n",
        "klipper_mcu_bytes_retransmit_total{mcu=\"mcu\"} 9\n",
        "klipper_mcu_clock_hertz{mcu=\"mcu\"} 119997266\n",
        "klipper_mcu_adj{mcu=\"mcu\"} 119990000.5\n",
        "klipper_toolhead_lead_seconds 1.25\n",
        "klipper_toolhead_stalls_total 1\n",
        "klipper_host_memavail_bytes 104775680\n",
        "klipper_print_state{state=\"printing\"} 1\n",
        "klipper_print_info{filename=\"benchy.gcode\"} 1\n",
        "klipper_state{state=\"ready\"} 1\n",
        "klipper_tmc_drv_status{stepper=\"stepper_x\",field=\"otpw\"} 1\n",
        "klipper_tmc_drv_status{stepper=\"stepper_x\",field=\"ot\"} 0\n",
        "klipper_tmc_drv_status{stepper=\"stepper_x\",field=\"cs_actual\"} 16\n",
        "klipper_heater_power_ratio{heater=\"heater_bed\"} 0.25\n",
        "klipper_temperature_celsius{sensor=\"chamber_fan\"} 31\n",
        "klipper_fan_speed_ratio{fan=\"chamber_fan\"} 0\n",
        "klipper_filament_detected{sensor=\"filament_sensor\"} 1\n",
    };
    for (want) |w| {
        if (std.mem.indexOf(u8, text, w) == null) {
            std.debug.print("missing: {s}in:\n{s}\n", .{ w, text });
            return error.TestFailed;
        }
    }
    try testing.expect(std.mem.indexOf(u8, text, "send_seq") == null);
    var o2 = testOut(a);
    try klipperMetrics(&o2, try std.json.parseFromSliceLeaky(J, a, "{\"print_stats\":{\"state\":\"standby\",\"filename\":\"\"}}", .{}));
    try testing.expect(std.mem.indexOf(u8, try o2.render(), "klipper_print_info") == null);
    // one HELP per family although two sensors/fans contribute
    try testing.expectEqual(@as(usize, 1), std.mem.count(u8, text, "# TYPE klipper_tmc_drv_status gauge"));
}

test "proc files" {
    var arena = std.heap.ArenaAllocator.init(testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    var o = testOut(a);
    try loadavg(&o, "0.51 0.40 0.33 2/131 1234\n");
    try meminfo(&o, "MemTotal:         250000 kB\nMemAvailable:     102320 kB\nShmem:              4096 kB\n");
    try pressure(&o, "memory", "some avg10=0.00 avg60=0.00 avg300=0.00 total=1500000\nfull avg10=0.00 avg60=0.00 avg300=0.00 total=250000\n");
    try procStat(&o, "cpu  100 0 50 1000 5 1 2 0 0 0\ncpu0 60 0 30 500 3 1 1 0 0 0\nintr 999 1 2 3\nctxt 4242\nprocs_running 2\n");
    try netDev(&o,
        \\Inter-|   Receive                                                |  Transmit
        \\ face |bytes    packets errs drop fifo frame compressed multicast|bytes    packets errs drop fifo colls carrier compressed
        \\    lo:    1000      10    0    0    0     0          0         0     1000      10    0    0    0     0       0          0
        \\ wlan0: 123456     789    1    2    0     0          0         0   654321     987    3    4    0     0       0          0
        \\
    );
    try wireless(&o,
        \\Inter-| sta-|   Quality        |   Discarded packets               | Missed | WE
        \\ face | tus | link level noise |  nwid  crypt   frag  retry   misc | beacon | 22
        \\ wlan0: 0000   58.  -52.  -256        0      0      0      0      0        0
        \\
    );
    try diskstats(&o, " 179       0 mmcblk0 100 0 2000 30 50 0 4000 70 0 90 100 0 0 0 0\n 179       1 mmcblk0p1 1 0 2 0 0 0 0 0 0 0 0\n");
    try osRelease(&o, "ID=datel\nVERSION_ID=\"1.3.0\"\nBUILD_ID=\"20261129\"\n");
    const text = try o.render();
    const want = [_][]const u8{
        "datel_load15 0.33\n",
        "datel_memory_available_bytes 104775680\n",
        "datel_pressure_stalled_seconds_total{resource=\"memory\",kind=\"full\"} 0.25\n",
        "datel_cpu_seconds_total{cpu=\"0\",mode=\"system\"} 0.3\n",
        "datel_interrupts_total 999\n",
        "datel_network_transmit_drop_total{device=\"wlan0\"} 4\n",
        "datel_wifi_signal_dbm{device=\"wlan0\"} -52\n",
        "datel_disk_written_bytes_total{device=\"mmcblk0\"} 2048000\n",
        "datel_disk_io_time_seconds_total{device=\"mmcblk0\"} 0.09\n",
        "datel_os_info{version=\"1.3.0\",build=\"20261129\"} 1\n",
    };
    for (want) |w| {
        if (std.mem.indexOf(u8, text, w) == null) {
            std.debug.print("missing: {s}in:\n{s}\n", .{ w, text });
            return error.TestFailed;
        }
    }
    try testing.expect(std.mem.indexOf(u8, text, "device=\"lo\"") == null);
    try testing.expect(std.mem.indexOf(u8, text, "mmcblk0p1") == null);
    try testing.expect(std.mem.indexOf(u8, text, "datel_cpu_seconds_total{cpu=\"\"") == null);
}

test "pid stat with a space and parenthesis in the name" {
    const s = parsePidStat("1234 (k1os (x) y) S 1 1234 1234 0 -1 4194560 100 0 0 0 250 50 0 0 20 0 3 0 100 12345678 900 4294967295").?;
    try testing.expectEqualStrings("k1os (x) y", s.comm);
    try testing.expectEqual(@as(f64, 300), s.cpu_ticks);
    try testing.expectEqual(@as(f64, 100), s.start_ticks);
    try testing.expectEqual(@as(f64, 900), s.rss_pages);
}

test "phase correction, bed mesh and probe" {
    var arena = std.heap.ArenaAllocator.init(testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const status = try std.json.parseFromSliceLeaky(J, a,
        \\{"phase_correction":{"enabled":true,"active":{"stepper_x":true,"stepper_y":false},
        \\ "link":{"mcu":{"kind":"UART","error_us":2.0,"rate_kbs":1.5,"budget_kbs":70.5,"holding":false}}},
        \\ "bed_mesh":{"probed_matrix":[[-0.03,0.25],[-0.5,0.125]]},"load_cell_probe":{"last_z_result":0.12}}
    , .{});
    var o = testOut(a);
    try klipperMetrics(&o, status);
    const text = try o.render();
    for ([_][]const u8{
        "klipper_phase_correction_enabled 1\n",
        "klipper_phase_correction_active{stepper=\"stepper_x\"} 1\n",
        "klipper_phase_correction_active{stepper=\"stepper_y\"} 0\n",
        "klipper_phase_correction_link_bytes_per_second{mcu=\"mcu\"} 1500\n",
        "klipper_phase_correction_link_budget_bytes_per_second{mcu=\"mcu\"} 70500\n",
        "klipper_phase_correction_holding{mcu=\"mcu\"} 0\n",
        "klipper_bed_mesh_min_millimeters -0.5\n",
        "klipper_bed_mesh_max_millimeters 0.25\n",
        "klipper_probe_last_z_millimeters 0.12\n",
    }) |want| try testing.expect(std.mem.indexOf(u8, text, want) != null);
}

test "no mesh and no probe yet give no series" {
    var arena = std.heap.ArenaAllocator.init(testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const status = try std.json.parseFromSliceLeaky(J, a,
        \\{"phase_correction":{"enabled":false,"active":null,"link":null},
        \\ "bed_mesh":{"probed_matrix":[[]]},"load_cell_probe":{"last_z_result":null}}
    , .{});
    var o = testOut(a);
    try klipperMetrics(&o, status);
    try testing.expectEqual(1, o.families.count());
}

test "supervisor and history from Moonraker" {
    var arena = std.heap.ArenaAllocator.init(testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    var o = testOut(a);
    try moonrakerMetrics(&o, .{
        .safety = try std.json.parseFromSliceLeaky(J, a,
            \\{"enabled":true,"alert_level":"warning","alerts":[{"rule":"x"}],"latched":false,"action_count":2}
        , .{}),
        .totals = try std.json.parseFromSliceLeaky(J, a,
            \\{"job_totals":{"total_jobs":174.0,"total_time":900.5,"total_print_time":800.0,"total_filament_used":2500.0}}
        , .{}),
    });
    const text = try o.render();
    for ([_][]const u8{
        "datel_safety_enabled 1\n",                  "datel_safety_level{level=\"ok\"} 0\n",
        "datel_safety_level{level=\"warning\"} 1\n", "datel_safety_alerts 1\n",
        "datel_safety_latched 0\n",                  "datel_safety_actions_total 2\n",
        "klipper_history_jobs 174\n",                "klipper_history_print_seconds 800\n",
        "klipper_history_filament_meters 2.5\n",
    }) |want| try testing.expect(std.mem.indexOf(u8, text, want) != null);

    var none = testOut(a);
    try moonrakerMetrics(&none, .{});
    try testing.expectEqual(0, none.families.count());
}

test "out of memory kills" {
    var arena = std.heap.ArenaAllocator.init(testing.allocator);
    defer arena.deinit();
    var o = testOut(arena.allocator());
    try vmstat(&o, "nr_free_pages 12\noom_kill 3\noom_kill_other 9\n");
    try testing.expect(std.mem.endsWith(u8, try o.render(), "datel_oom_kills_total 3\n"));
}
