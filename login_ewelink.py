import base64, hashlib, hmac, json, os, sys, time, urllib.parse
import requests

APP_ID = "2YE8DEDxBlWlPoQRiRDCKg5Nn6bPsEnk"
APP_SECRET = os.environ["EWELINK_APP_SECRET"]   # export EWELINK_APP_SECRET=...
REDIRECT_URL = "https://127.0.0.1"
DEVICE_ID = "100258119a"                    # e.g. 10012345ab
TOKEN_FILE = "ewelink_token.json"
# Region host: cn / as / eu / us (the region you get back in the redirect)
HOSTS = {
    "cn": "https://cn-apia.coolkit.cn",
    "as": "https://as-apia.coolkit.cc",
    "eu": "https://eu-apia.coolkit.cc",
    "us": "https://us-apia.coolkit.cc",
}

def sign(msg: str) -> str:
    return base64.b64encode(
        hmac.new(APP_SECRET.encode(), msg.encode(), hashlib.sha256).digest()
    ).decode()

# ---------- Step 1: print login URL ----------
def login_url():
    seq = str(int(time.time() * 1000))
    params = {
        "clientId": APP_ID,
        "redirectUrl": REDIRECT_URL,
        "grantType": "authorization_code",
        "state": "garage",
        "nonce": "abcd1234",
        "authorization": sign(f"{APP_ID}_{seq}"),
        "seq": seq,
    }
    return "https://c2ccdn.coolkit.cc/oauth/index.html?" + urllib.parse.urlencode(params)

# ---------- Step 2: exchange code for token ----------
def get_token(code, region):
    body = json.dumps({"code": code, "redirectUrl": REDIRECT_URL,
                       "grantType": "authorization_code"})
    r = requests.post(
        HOSTS[region] + "/v2/user/oauth/token",
        data=body,
        headers={"Content-Type": "application/json",
                 "X-CK-Appid": APP_ID,
                 "Authorization": "Sign " + sign(body)},
    ).json()
    if r.get("error"):
        sys.exit(f"Token error: {r}")
    d = r["data"]
    tok = {"region": region, "at": d["accessToken"], "rt": d["refreshToken"],
           "at_expires": d["atExpiredTime"]}
    json.dump(tok, open(TOKEN_FILE, "w"))
    return tok

def refresh(tok):
    r = requests.post(
        HOSTS[tok["region"]] + "/v2/user/refresh",
        json={"rt": tok["rt"]},
        headers={"Authorization": "Bearer " + tok["at"], "X-CK-Appid": APP_ID},
    ).json()
    if r.get("error"):
        sys.exit(f"Refresh failed, re-run login: {r}")
    tok["at"], tok["rt"] = r["data"]["at"], r["data"]["rt"]
    json.dump(tok, open(TOKEN_FILE, "w"))
    return tok

def load_token():
    tok = json.load(open(TOKEN_FILE))
    if time.time() * 1000 > tok["at_expires"] - 86400_000:   # refresh 1 day early
        tok = refresh(tok)
    return tok

# ---------- Step 3: control the device ----------
def set_switch(state="on", outlet=0):
    tok = load_token()
    r = requests.post(
        HOSTS[tok["region"]] + "/v2/device/thing/status",
        json={"type": 1, "id": DEVICE_ID,
              "params": {"switches": [{"switch": state, "outlet": outlet}]}},
        headers={"Authorization": "Bearer " + tok["at"], "X-CK-Appid": APP_ID},
    ).json()
    print(r)
    return r

def pulse(seconds=1):
    set_switch("on")
    time.sleep(seconds)
    set_switch("off")

def list_devices():
    tok = load_token()
    r = requests.get(
        HOSTS[tok["region"]] + "/v2/device/thing",
        headers={"Authorization": "Bearer " + tok["at"], "X-CK-Appid": APP_ID},
    ).json()
    for t in r.get("data", {}).get("thingList", []):
        d = t["itemData"]
        print(d.get("deviceid"), "|", d.get("name"), "| online:", d.get("online"),
              "| model:", d.get("productModel"))
    if r.get("error"):
        print(r)
def get_status():
    tok = load_token()
    r = requests.get(
        HOSTS[tok["region"]] + "/v2/device/thing/status",
        params={"type": 1, "id": DEVICE_ID, "params": "switch|switches|pulse|pulseWidth"},
        headers={"Authorization": "Bearer " + tok["at"], "X-CK-Appid": APP_ID},
    ).json()
    print(json.dumps(r, indent=2))

if __name__ == "__main__":
    if len(sys.argv) == 1:
        pulse()
    elif sys.argv[1] == "login":
        print("Open this in a browser and log in:\n", login_url())
    elif sys.argv[1] == "token":
        get_token(sys.argv[2], sys.argv[3])      # code, region
        print("Token saved.")
    elif sys.argv[1] == "list":
        list_devices()
    elif sys.argv[1] == "status":
        get_status()