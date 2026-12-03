"""Run:  python tests/test_bot.py   (no API keys or internet needed; both model providers are stubbed)"""
import base64
import hashlib
import hmac
import json
import os
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace as NS

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
TMP = Path(tempfile.mkdtemp())
os.environ["LEADS_FILE"] = str(TMP / "leads.jsonl")
os.environ["INVENTORY_CACHE"] = str(TMP / "cache" / "inventory_latest.csv")
os.environ["INVENTORY_UPLOAD_TOKEN"] = "upload-test-token"

import inventory as inv  # noqa: E402
import server  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

passed = 0


def check(name, cond, detail=""):
    global passed
    assert cond, f"FAIL: {name} {detail}"
    passed += 1
    print(f"  ok  {name}")


def b64u(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def make_token(secret: str, exp: int) -> str:
    payload = b64u(json.dumps({"exp": exp}, separators=(",", ":")).encode())
    sig = b64u(hmac.new(secret.encode(), payload.encode(), hashlib.sha256).digest())
    return f"{payload}.{sig}"


# ---------------------------------------------------------------- data
print("data")
check("10,799 stones loaded", len(inv.INV) == 10799)
check("stock numbers unique", inv.INV["stock"].is_unique)
r = inv.INV[inv.INV["stock"] == "20180464"].iloc[0]
check("price treated as per-carat (total = ppc x carat)", abs(r["total"] - r["ppc"] * r["carat"]) < 0.01)

# ---------------------------------------------------------------- search
print("search")
res = inv.search_inventory(shape="pear", min_carat=1, max_carat=1.2, color_from="D", color_to="F", min_clarity="VS2", rose_cut=False)
check("pear D-F VS2+ finds stones", res["total_matches"] > 0)
check("pear results satisfy every filter", all(
    1 <= c["carat"] <= 1.2 and "D" <= c["color"][0] <= "F" and "Rose" not in c["shape"] for c in res["results"]))
check("unknown shape returns suggestions", inv.search_inventory(shape="unicorn")["available_shapes_sample"])
check("untreated_only excludes treated stones", all("treatments" not in c for c in inv.search_inventory(untreated_only=True, shape="oval", limit=10)["results"]))
check("limit is capped at 10", len(inv.search_inventory(limit=500)["results"]) == 10)

# ---------------------------------------------------------------- leads
print("leads")
check("rejects unknown stock", "error" in inv.record_request(["nope"], "A", "a@b.com"))
check("records a hold", inv.record_request(["20150381"], "Test Buyer", "buyer@example.com", "hold").get("ok"))

# ---------------------------------------------------------------- Gemini request/response shape
print("gemini (stubbed Google response)")
schema = server._gemini_schema(server.TOOLS[0]["input_schema"])
check("gemini schema uses uppercase types", schema["type"] == "OBJECT" and schema["properties"]["shape"]["type"] == "ARRAY")
check("gemini schema drops keywords Gemini rejects", "minimum" not in json.dumps(schema) and "additionalProperties" not in json.dumps(schema))
decls = server._gemini_tools()
check("four function declarations", [d["name"] for d in decls] == ["search_inventory", "get_diamond", "inventory_overview", "request_quote_or_hold"])

sent = []
gemini_replies = [
    # round 1: model asks for a search (with a thought signature that must be sent back unchanged)
    {"candidates": [{"content": {"role": "model", "parts": [
        {"functionCall": {"name": "search_inventory", "args": {"shape": ["pear"], "min_carat": 1, "max_carat": 1.5, "limit": 3}},
         "thoughtSignature": "sig-abc"}]}}]},
    # round 2: final answer
    {"candidates": [{"content": {"role": "model", "parts": [{"text": "I found "}, {"text": "pears for you."}]}}]},
]


def fake_gemini_post(body):
    sent.append(json.loads(json.dumps(body)))
    if len(sent) <= len(gemini_replies):
        return gemini_replies[len(sent) - 1]
    return {"candidates": [{"content": {"role": "model", "parts": [{"text": "ok"}]}}]}  # later tests: plain answer


server._gemini_post = fake_gemini_post
server.PROVIDER = "gemini"
client = TestClient(server.app)

r = client.post("/api/chat", json={"messages": [{"role": "user", "content": "1 to 1.5ct pear?"}]})
j = r.json()
check("gemini chat returns reply and cards", r.status_code == 200 and j["reply"] == "I found pears for you." and 1 <= len(j["cards"]) <= 10, str(r.text[:200]))
check("system prompt sent as systemInstruction", sent[0]["systemInstruction"]["parts"][0]["text"].startswith("You are the inventory assistant"))
check("tools sent as functionDeclarations", sent[0]["tools"][0]["functionDeclarations"][0]["name"] == "search_inventory")
second = sent[1]["contents"]
check("model turn with thought signature is sent back unchanged", second[-2]["parts"][0].get("thoughtSignature") == "sig-abc")
check("tool result sent as functionResponse", "functionResponse" in second[-1]["parts"][0] and "result" in second[-1]["parts"][0]["functionResponse"]["response"])

# ---------------------------------------------------------------- Anthropic path (stubbed)
print("anthropic (stubbed Claude)")


class FakeClaude:
    def __init__(self):
        self.calls = []
        self.messages = self

    def create(self, **kw):
        self.calls.append(kw)
        if len(self.calls) % 2 == 1:
            return NS(stop_reason="tool_use", content=[
                NS(type="text", text="Searching."),
                NS(type="tool_use", id="tu_1", name="search_inventory",
                   input={"shape": ["pear"], "min_carat": 1, "max_carat": 1.2, "limit": 3}),
            ])
        payload = json.loads(kw["messages"][-1]["content"][0]["content"])
        return NS(stop_reason="end_turn", content=[NS(type="text", text=f"Found {len(payload['results'])} pears.")])


fake = FakeClaude()
server._anthropic_client = lambda: fake
server.PROVIDER = "anthropic"
r = client.post("/api/chat", json={"messages": [{"role": "user", "content": "1ct pear?"}]})
j = r.json()
check("anthropic chat returns reply and cards", r.status_code == 200 and j["reply"].startswith("Found ") and 1 <= len(j["cards"]) <= 10)
check("anthropic gets system prompt and four tools", fake.calls[0]["system"] and len(fake.calls[0]["tools"]) == 4)
server.PROVIDER = "gemini"

# ---------------------------------------------------------------- history rules
print("history and limits")
r = client.post("/api/chat", json={"messages": [{"role": "assistant", "content": "hi"}]})
check("rejects history with no user message", r.status_code == 400)
server.RATE_LIMIT = 3
server._hits.clear()
codes = [client.post("/api/chat", json={"messages": [{"role": "user", "content": "x"}]}).status_code for _ in range(5)]
check("per-minute rate limit kicks in", codes[:3] == [200, 200, 200] and 429 in codes[3:], str(codes))
server.RATE_LIMIT = 15
server._hits.clear()
server.DAILY_LIMIT = 2
server._day.update(date=None, count=0)
codes = [client.post("/api/chat", json={"messages": [{"role": "user", "content": "x"}]}).status_code for _ in range(3)]
check("daily limit stops the 3rd message", codes == [200, 200, 429], str(codes))
server.DAILY_LIMIT = 500
server._day.update(date=None, count=0)

# ---------------------------------------------------------------- website login gate
print("login gate")
SECRET = "site-secret-for-tests"
server.WIDGET_SECRET = SECRET
server._hits.clear()
good = make_token(SECRET, int(time.time()) + 600)
r = client.post("/api/chat", json={"messages": [{"role": "user", "content": "hi"}]})
check("no token -> 401 when login gate is on", r.status_code == 401, str(r.status_code))
r = client.post("/api/chat", json={"messages": [{"role": "user", "content": "hi"}]}, headers={"Authorization": "Bearer " + good})
check("valid token -> allowed", r.status_code == 200, str(r.status_code))
expired = make_token(SECRET, int(time.time()) - 5)
r = client.post("/api/chat", json={"messages": [{"role": "user", "content": "hi"}]}, headers={"Authorization": "Bearer " + expired})
check("expired token -> 401", r.status_code == 401)
forged = make_token("someone-else", int(time.time()) + 600)
r = client.post("/api/chat", json={"messages": [{"role": "user", "content": "hi"}]}, headers={"Authorization": "Bearer " + forged})
check("token signed with another secret -> 401", r.status_code == 401)
tampered = good.split(".")[0] + "." + "A" * 43
r = client.post("/api/chat", json={"messages": [{"role": "user", "content": "hi"}]}, headers={"Authorization": "Bearer " + tampered})
check("tampered signature -> 401", r.status_code == 401)
check("health says login is required", client.get("/health").json()["login_required"] is True)
server.WIDGET_SECRET = ""

# ---------------------------------------------------------------- upload endpoint
print("upload")
check("status endpoint is public", client.get("/api/inventory/status").json()["rows"] == 10799)
csv_bytes = Path(inv.CSV_PATH).read_bytes()
r = client.post("/api/inventory/upload", content=csv_bytes, headers={"Authorization": "Bearer wrong"})
check("upload with wrong token -> 401", r.status_code == 401)
half = "\n".join(Path(inv.CSV_PATH).read_text(encoding="utf-8-sig").splitlines()[:300]).encode()
r = client.post("/api/inventory/upload", content=half, headers={"Authorization": "Bearer upload-test-token"})
check("truncated upload refused (422), old data kept", r.status_code == 422 and len(inv.INV) == 10799, str(r.status_code))

print("laptop check-in and freshness")
check("status shows stale before any check-in", client.get("/api/inventory/status").json()["stale"] is True)
r = client.post("/api/inventory/checkin", json={"note": "ok"}, headers={"Authorization": "Bearer wrong"})
check("check-in with wrong token -> 401", r.status_code == 401)
r = client.post("/api/inventory/checkin", json={"note": "ok"}, headers={"Authorization": "Bearer upload-test-token"})
check("check-in with right token recorded", r.status_code == 200)
st = client.get("/api/inventory/status").json()
check("status not stale after check-in", st["stale"] is False and st["minutes_since_checkin"] is not None)
check("status reports where the loaded file came from", st["source"] in ("starter file", "last good copy", "uploaded") and st["sha256"])

print(f"\nAll {passed} checks passed")
