#!/usr/bin/env bash
# Copies each channel's secrets from /root/<repo>/local_env.sh into nyxxxtech-ai/<repo> GitHub secrets.
# Values are never printed. Temp env files are created with 600 perms and deleted immediately.
set -u
source /root/local_env.sh >/dev/null 2>&1
NYX="$NYX_GH_TOKEN"
TMP=$(mktemp -d)
chmod 700 "$TMP"
KEYS="GEMINI_API_KEYS GEMINI_API_KEY GEMINI_JUDGE_API_KEY PEXELS_API_KEY PIXABAY_API_KEY NASA_API_KEY COVERR_API_KEY KLIPY_API_KEY FREESOUND_API_KEY YT_CLIENT_ID YT_CLIENT_SECRET YT_REFRESH_TOKEN DM_API_KEY DM_API_SECRET DM_USERNAME DM_PASSWORD RUMBLE_EMAIL RUMBLE_PASSWORD RUMBLE_CHANNEL_ID FB_PAGE_ID IG_USER_ID FB_PAGE_TOKEN BEACONS_LINK"
for c in yt-auto yt-auto-ch2 yt-auto-ch3 yt-auto-ch4 yt-auto-ch5; do
  f="$TMP/$c.env"
  env -i KEYS="$KEYS" bash -c "source /root/$c/local_env.sh >/dev/null 2>&1; for k in \$KEYS; do v=\${!k:-}; [ -n \"\$v\" ] && printf '%s=%s\n' \"\$k\" \"\$v\"; done" > "$f"
  chmod 600 "$f"
  echo "GH_FLEET_TOKEN=$NYX" >> "$f"
  n=$(wc -l < "$f")
  if GH_TOKEN="$NYX" gh secret set -f "$f" -R "nyxxxtech-ai/$c" >/dev/null 2>&1; then
    echo "$c: $n secrets set"
  else
    echo "$c: FAILED"
  fi
  rm -f "$f"
done
rm -rf "$TMP"
