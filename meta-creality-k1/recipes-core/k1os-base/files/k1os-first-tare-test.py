#!/usr/bin/env python3
"""k1os-first-tare against a Moonraker stand-in: k1os-first-tare-test.py <k1os-first-tare>"""
import http.server, json, os, subprocess, sys, tempfile, threading, urllib.parse

SCRIPT = sys.argv[1]
HEAD = ("[printer]\n#*# <---------------------- SAVE_CONFIG ---------------------->\n"
        "#*# [load_cell_probe]\n#*# counts_per_gram = 116.71463\n")
TARE = "#*# reference_tare_counts = 169576, -417769, 15719, -361434\n"


class Moonraker(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def answer(self, code, result):
        body = json.dumps({"result": result}).encode()
        self.send_response(code)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        s = self.server
        s.asked += 1
        info, prn, idle = s.states[min(s.asked // 2, len(s.states) - 1)]
        if self.path.startswith("/printer/info"):
            self.answer(200, {"state": info})
        else:
            self.answer(200, {"status": {"print_stats": {"state": prn}, "idle_timeout": {"state": idle}}})

    def do_POST(self):
        s = self.server
        script = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)["script"][0]
        s.scripts.append((script, s.asked))
        if script.startswith("LOAD_CELL") and s.refuse:
            return self.answer(400, "no")
        if script == "SAVE_CONFIG":
            open(s.cfg, "w").write(HEAD + TARE)
        self.answer(200, "ok")


def run(states, text=HEAD, refuse=False):
    with tempfile.TemporaryDirectory() as d:
        s = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Moonraker)
        s.states, s.refuse, s.asked, s.scripts = states, refuse, 0, []
        s.cfg = os.path.join(d, "printer.cfg")
        marker = os.path.join(d, ".k1os-tare-pending")
        open(s.cfg, "w").write(text)
        open(marker, "w").close()
        threading.Thread(target=s.serve_forever, daemon=True).start()
        env = dict(os.environ, K1OS_MOONRAKER="http://127.0.0.1:%d" % s.server_port,
                   K1OS_CONFIG_DIR=d, K1OS_POLL="0.02")
        rc = subprocess.run([sys.executable, SCRIPT], env=env, timeout=30,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode
        s.shutdown()
        return rc, [x for x, _ in s.scripts], [n for _, n in s.scripts], os.path.exists(marker)


READY = ("ready", "standby", "Idle")
BOTH = ["LOAD_CELL_CALIBRATE TARE=true SAVE=true", "SAVE_CONFIG"]

rc, scripts, _, marker = run([READY])
assert (rc, scripts, marker) == (0, BOTH, False), (rc, scripts, marker)

# it waits for Klipper, a print, a pause and a running command
for busy in (("startup", "standby", "Idle"), ("error", "standby", "Idle"), ("ready", "printing", "Printing"),
             ("ready", "paused", "Idle"), ("ready", "standby", "Printing")):
    rc, scripts, asked, marker = run([busy] * 5 + [READY])
    assert (rc, scripts, marker) == (0, BOTH, False) and asked[0] >= 10, (busy, rc, scripts, asked)

# a tare that is there already is left alone
rc, scripts, _, marker = run([READY], HEAD + TARE)
assert (rc, scripts, marker) == (0, [], False), (rc, scripts, marker)

# refused: a few attempts, nothing saved, and again at the next start
rc, scripts, _, marker = run([READY], refuse=True)
assert (rc, scripts, marker) == (1, BOTH[:1] * 3, True), (rc, scripts, marker)
print("k1os-first-tare: ok")
