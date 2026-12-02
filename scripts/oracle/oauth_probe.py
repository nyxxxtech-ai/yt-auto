"""Refresh each channel's YouTube OAuth token (no API quota used). Prints ok / dead per channel; never prints secrets."""
import os, sys, json, time, urllib.request, urllib.parse, urllib.error
FLEET = os.environ.get("FLEET_DIR", "/opt/yt-auto-fleet")
out = {}
for ch in ["yt-auto", "yt-auto-ch2", "yt-auto-ch3", "yt-auto-ch4", "yt-auto-ch5"]:
    env = {}
    try:
        for ln in open(f"{FLEET}/{ch}/local_env.sh"):
            ln = ln.strip()
            if ln.startswith("export "):
                ln = ln[7:]
            if "=" in ln and not ln.startswith("#"):
                k, v = ln.split("=", 1)
                env[k.strip()] = v.strip().strip('"').strip("'")
    except OSError:
        out[ch] = "no-env"; continue
    cid, sec, rt = env.get("YT_CLIENT_ID"), env.get("YT_CLIENT_SECRET"), env.get("YT_REFRESH_TOKEN")
    if not (cid and sec and rt):
        out[ch] = "missing-creds"; continue
    data = urllib.parse.urlencode({"client_id": cid, "client_secret": sec, "refresh_token": rt,
                                   "grant_type": "refresh_token"}).encode()
    try:
        with urllib.request.urlopen(urllib.request.Request("https://oauth2.googleapis.com/token", data=data), timeout=20) as r:
            j = json.load(r)
            out[ch] = "ok" if j.get("access_token") else "no-token"
    except urllib.error.HTTPError as e:
        try:
            err = json.load(e).get("error", str(e.code))
        except Exception:
            err = str(e.code)
        out[ch] = f"dead:{err}"
    except Exception as e:
        out[ch] = f"unreachable:{type(e).__name__}"
out["_ts"] = int(time.time())
print(json.dumps(out))
if len(sys.argv) > 1:
    json.dump(out, open(sys.argv[1], "w"))
