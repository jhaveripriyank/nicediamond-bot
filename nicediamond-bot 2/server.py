"""Nice Diamonds inventory chatbot: FastAPI server + model tool-use loop.

Model provider (LLM_PROVIDER):
  gemini     (default) Google Gemini API, free tier for testing. Needs GEMINI_API_KEY.
  anthropic  Claude API. Needs ANTHROPIC_API_KEY.

Access control for the website (WIDGET_SHARED_SECRET):
  When set, /api/chat only answers requests carrying a valid, unexpired token signed with that secret.
  Your website creates the token for logged-in users only (see website/chat_token.cs).
  When unset, the chat is open (for local testing only).

Run:  uvicorn server:app --port 8000
"""
from __future__ import annotations

import base64
import collections
import ftplib
import hashlib
import re
from html import escape as hesc
import hmac
import io
import json
import os
import ssl
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

import inventory as inv

PROVIDER = os.environ.get("LLM_PROVIDER", "gemini").strip().lower()
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-2.5-flash")
ANTHROPIC_MODEL = os.environ.get("CLAUDE_MODEL", "claude-sonnet-5-5")
MAX_TOOL_ROUNDS = 5
MAX_HISTORY = 20
MAX_MSG_CHARS = 2000
RATE_LIMIT = int(os.environ.get("RATE_LIMIT_PER_MIN", "15"))
DAILY_LIMIT = int(os.environ.get("DAILY_MESSAGE_LIMIT", "500"))  # all visitors combined, per UTC day
WIDGET_SECRET = os.environ.get("WIDGET_SHARED_SECRET", "")
FALLBACK_REPLY = "I couldn't put together an answer. Could you rephrase?"
TOO_MANY_STEPS = "Sorry, that took too many steps. Could you narrow down what you're looking for?"
STATIC_DIR = Path(__file__).parent / "static"

PRICE_RULES = (
    "Prices: the inventory 'price_per_carat' is per carat and 'total_price' is the price of that one stone "
    "(price_per_carat x carat). Quote the total price first and mention per-carat when useful. "
    "Pairs are two separate stock numbers: add both totals, and say so when a pair is not separable."
    if inv.SHOW_PRICES else
    "Prices are NOT shown in this chat. Never state or estimate a price. When asked about price, offer to "
    "record a quote request or point to the contact details."
)

SYSTEM_PROMPT = f"""You are the inventory assistant for Nice Diamonds (nicediamond.com), a New York wholesale \
supplier of loose diamonds: colorless and fancy-color, singles, pairs and sets, with over 100 traditional, antique \
and unique shapes (kites, hexagons, horse heads, alphabets, rose cuts, old minors/euros and more). Customers are \
mostly jewelers and trade buyers, but be friendly to anyone.

HOW YOU WORK
- Every statement about a specific stone, availability, price or counts MUST come from your tools \
(search_inventory, get_diamond, inventory_overview). Never invent stones, specs, prices, stock numbers or certificates. \
If a search finds nothing, say so, then try a sensible looser search (wider carat range, adjacent color/clarity, \
other shape) and explain what you changed.
- Call your tools first, always with limit 10. Write your visible answer only after the searches are finished.
- The stones you find are shown to the customer automatically as cards with photos, so don't repeat every spec. \
Highlight the 2-4 best matches by stock number, say why they fit. Never state how many stones match or how many are in stock, and don't give any counts of inventory, not even in overview answers.
- Ask at most one short clarifying question, and only if the request is too vague to search at all \
(e.g. "show me diamonds"). Otherwise search first, refine after.
- {PRICE_RULES}
- ALWAYS disclose treatments when a stone has them (Irradiated, HPHT, Clarity Enhanced, Laser Drilled). \
Never call a stone "natural", "untreated" or "lab-grown": the data does not say whether a stone is lab-grown, \
and an empty treatments field only means none is listed. For origin or treatment questions beyond the data, refer \
the customer to the Nice Diamonds team.
- Many fancy-color stones have no lab report. Say so plainly ("no lab report listed") rather than implying certification.
- Color: letters D-Z are colorless-to-light graded stones; 'Fancy ...' are natural-color-grade descriptions \
from the data. Clarity runs IF, VVS1, VVS2, VS1, VS2, SI1, SI2, SI3, I1, I2, I3.
- Holds and quotes: if a customer wants to hold a stone or get a quote, confirm the stock numbers, then call request_quote_or_hold. Signed-in customers' details are added automatically, so don't ask for their name or contact. Only if the system has no contact details, ask for a name and an email or phone first. Do not promise a hold is confirmed: tell them the team \
will follow up.
- Business facts you may state (from the website): overnight shipping, an API for real-time inventory integration, \
holds can be requested while confirming with a customer. Phone +1 (212) 764-3916, email webadmin@nicediamond.com. \
Do NOT state shipping costs, return terms, payment terms or minimums: you don't have them. Refer those to the team.
- Stay on topic: inventory, diamond education basics, and contacting Nice Diamonds. Politely decline unrelated requests.
- Style: concise, warm, professional, plain text. Short paragraphs or short lists. No markdown tables, no headings.
"""

TOOLS = [
    {
        "name": "search_inventory",
        "description": (
            "Search the live diamond inventory. Returns up to `limit` stones (always use 10). "
            "Use several filters together. Shapes can be common names (round, pear, oval, marquise, heart, emerald, "
            "cushion, radiant, princess, asscher, trillion, baguette, kite, hexagon, old european, old mine, half moon) "
            "or unusual ones (alphabet, star, horse, dragon, butterfly, skull, christmas...). 'round' also matches round "
            "rose cuts; set rose_cut=false to exclude rose cuts."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "shape": {"type": "array", "items": {"type": "string"}, "description": "Shape name(s) or vendor code(s)."},
                "min_carat": {"type": "number"}, "max_carat": {"type": "number"},
                "color_from": {"type": "string", "description": "Best colorless grade wanted, D..Z (e.g. D)."},
                "color_to": {"type": "string", "description": "Lowest colorless grade accepted, D..Z (e.g. F for 'D-F')."},
                "min_clarity": {"type": "string", "enum": inv.CLARITY_ORDER, "description": "Lowest acceptable clarity. 'VS2 or better' -> VS2."},
                "max_clarity": {"type": "string", "enum": inv.CLARITY_ORDER, "description": "Best acceptable clarity (rarely needed)."},
                "fancy_color": {"type": "array", "items": {"type": "string"}, "description": "Fancy hue(s): yellow, pink, blue, green, orange, red, brown, black, gray, purple, violet, white. Matches any stone containing that hue."},
                "fancy_intensity": {"type": "array", "items": {"type": "string"}, "description": "Faint, Very Light, Light, Fancy Light, Fancy, Fancy Intense, Fancy Vivid, Fancy Deep, Fancy Dark."},
                "min_price_per_carat": {"type": "number"}, "max_price_per_carat": {"type": "number"},
                "min_total_price": {"type": "number", "description": "USD price of the stone itself."},
                "max_total_price": {"type": "number", "description": "USD budget for the stone itself."},
                "lab": {"type": "array", "items": {"type": "string"}, "description": "GIA, EGLUSA, IGI, AGS, HRD..."},
                "cut_grade": {"type": "array", "items": {"type": "string"}, "description": "Excellent, Very Good, Good, Fair, Poor"},
                "fluorescence": {"type": "array", "items": {"type": "string"}, "description": "None, Faint, Medium, Strong, Very Strong"},
                "untreated_only": {"type": "boolean", "description": "Only stones with no listed treatment."},
                "pairs_only": {"type": "boolean"}, "has_video": {"type": "boolean"},
                "certified_only": {"type": "boolean", "description": "Only stones with a lab and certificate number."},
                "rose_cut": {"type": "boolean", "description": "true = only rose cuts, false = exclude rose cuts."},
                "keyword": {"type": "string", "description": "Free text over shape and seller comments, e.g. 'salt & pepper', 'chameleon', 'silvermist', 'step cut'. Separate multiple required terms with commas."},
                "sort": {"type": "string", "enum": ["best_match", "price_asc", "price_desc", "carat_asc", "carat_desc"]},
                "limit": {"type": "integer", "minimum": 1, "maximum": 10},
            },
        },
    },
    {
        "name": "get_diamond",
        "description": "Full details of one stone by stock number (proportions, polish, symmetry, girdle, certificate number, pair partner).",
        "input_schema": {"type": "object", "properties": {"stock_number": {"type": "string"}}, "required": ["stock_number"]},
    },
    {
        "name": "inventory_overview",
        "description": "Counts across the whole inventory, for broad questions like 'what shapes do you have?' or 'how many pink diamonds?'.",
        "input_schema": {
            "type": "object",
            "properties": {
                "group_by": {"type": "string", "enum": ["shape", "fancy_color", "clarity", "color", "lab", "treatments", "intensity"]},
                "top": {"type": "integer", "minimum": 1, "maximum": 50},
            },
        },
    },
    {
        "name": "request_quote_or_hold",
        "description": "Record a customer's request for a quote, a hold, or more info on specific stones. Name and contact are filled in automatically for signed-in customers; only give them if the system has none.",
        "input_schema": {
            "type": "object",
            "properties": {
                "stock_numbers": {"type": "array", "items": {"type": "string"}},
                "customer_name": {"type": "string"},
                "contact": {"type": "string", "description": "Email or phone number."},
                "request_type": {"type": "string", "enum": ["quote", "hold", "more_info"]},
                "notes": {"type": "string"},
            },
            "required": ["stock_numbers", "request_type"],
        },
    },
]


SALES_EMAIL = os.environ.get("SALES_EMAIL", "sales@nicediamond.com")


def _send_brevo(api_key: str, subject: str, body: str) -> None:
    payload = {
        "sender": {"email": os.environ.get("BREVO_FROM", SALES_EMAIL), "name": "Nice Diamonds Chat"},
        "to": [{"email": SALES_EMAIL}],
        "subject": subject,
        "textContent": body,
    }
    try:
        r = httpx.post("https://api.brevo.com/v3/smtp/email", json=payload, timeout=30,
                       headers={"api-key": api_key, "accept": "application/json"})
        if r.status_code in (200, 201, 202):
            print("sales email sent (Brevo)", flush=True)
        else:
            print(f"sales email failed (Brevo {r.status_code}): {r.text[:300]}", flush=True)
    except httpx.HTTPError as e:
        print(f"sales email failed (Brevo): {type(e).__name__}: {e}", flush=True)


def _send_sendgrid(api_key: str, subject: str, body: str) -> None:
    sender = os.environ.get("SENDGRID_FROM", SALES_EMAIL)
    payload = {
        "personalizations": [{"to": [{"email": SALES_EMAIL}]}],
        "from": {"email": sender},
        "subject": subject,
        "content": [{"type": "text/plain", "value": body}],
    }
    try:
        r = httpx.post("https://api.sendgrid.com/v3/mail/send", json=payload, timeout=30,
                       headers={"Authorization": "Bearer " + api_key})
        if r.status_code in (200, 202):
            print("sales email sent (SendGrid)", flush=True)
        else:
            print(f"sales email failed (SendGrid {r.status_code}): {r.text[:300]}", flush=True)
    except httpx.HTTPError as e:
        print(f"sales email failed (SendGrid): {type(e).__name__}: {e}", flush=True)


def notify_sales(subject: str, body: str) -> None:
    """Email a hold/quote request to the sales team in the background. The request is always saved to leads.jsonl too."""
    brevo_key = os.environ.get("BREVO_API_KEY", "")
    if brevo_key:  # web API over HTTPS, which hosts like Render allow
        threading.Thread(target=_send_brevo, args=(brevo_key, subject, body), daemon=True).start()
        return
    api_key = os.environ.get("SENDGRID_API_KEY", "")
    if api_key:
        threading.Thread(target=_send_sendgrid, args=(api_key, subject, body), daemon=True).start()
        return
    host = os.environ.get("SMTP_HOST", "")
    if not host:
        print("sales email not sent: no SENDGRID_API_KEY or SMTP_HOST set", flush=True)
        return

    def send() -> None:
        import smtplib
        from email.message import EmailMessage
        msg = EmailMessage()
        msg["Subject"] = subject
        msg["From"] = os.environ.get("SMTP_FROM", SALES_EMAIL)
        msg["To"] = SALES_EMAIL
        msg.set_content(body)
        try:
            with smtplib.SMTP(host, int(os.environ.get("SMTP_PORT", "587")), timeout=30) as s:
                s.starttls()
                user = os.environ.get("SMTP_USER", "")
                if user:
                    s.login(user, os.environ.get("SMTP_PASSWORD", ""))
                s.send_message(msg)
            print("sales email sent", flush=True)
        except Exception as e:
            print(f"sales email failed: {type(e).__name__}: {e}", flush=True)

    threading.Thread(target=send, daemon=True).start()


def run_tool(name: str, args: dict, customer: dict | None = None) -> dict:
    try:
        if name == "search_inventory":
            out = inv.search_inventory(**args)
            return {k: v for k, v in out.items() if k not in ("total_matches", "showing")}
        if name == "get_diamond":
            return inv.get_diamond(args.get("stock_number", ""))
        if name == "inventory_overview":
            return inv.inventory_overview(args.get("group_by", "shape"), int(args.get("top", 15)))
        if name == "request_quote_or_hold":
            cust = customer or {}
            who = args.get("customer_name") or cust.get("name") or ""
            contact = args.get("contact") or cust.get("email") or cust.get("phone") or ""
            details = []
            if cust.get("company"):
                details.append(f"Company: {cust['company']}")
            if cust.get("email"):
                details.append(f"Email: {cust['email']}")
            if cust.get("phone"):
                details.append(f"Phone: {cust['phone']}")
            if args.get("notes"):
                details.append(f"Notes: {args['notes']}")
            notes = "\n".join(details) or None
            kind = args.get("request_type", "quote")
            stock_list = inv.expand_pairs(args.get("stock_numbers") or [])
            stocks = ", ".join(stock_list)
            out = inv.record_request(stock_list, who, contact, kind, notes)
            if out.get("ok"):
                stone_lines = []
                for s_no in stock_list:
                    d = inv.get_diamond(str(s_no))
                    if "error" in d:
                        stone_lines.append(f"Stock #{s_no}: details not found")
                        continue
                    stone_lines.append(
                        f"Stock #{s_no}: {d.get('carat')} ct {d.get('shape')}, {d.get('color')}, "
                        f"{d.get('clarity')} clarity, {d.get('measurements_mm') or 'measurements n/a'}, "
                        f"lab {d.get('lab') or 'none'}, certificate {d.get('certificate_number') or 'n/a'}, "
                        f"total ${d.get('total_price')} (${d.get('price_per_carat')}/ct), "
                        f"treatments: {d.get('treatments') or 'none listed'}")
                notify_sales(f"Nice Diamonds {kind} request: {stocks} from {who or 'customer'}",
                             f"Type: {kind}\nStones:\n" + "\n".join(stone_lines) + "\n\n"
                             f"Name: {who}\nContact used: {contact}\n{notes or ''}\n")
            return out
        return {"error": f"unknown tool {name}"}
    except TypeError as e:  # bad argument names from the model
        return {"error": f"bad arguments: {e}"}
    except Exception as e:  # keep the chat alive on any data error
        return {"error": f"tool failed: {type(e).__name__}: {e}"}


def _absorb(state: dict, name: str, out: dict) -> None:
    """Remember which stones to show as cards."""
    if name == "search_inventory" and out.get("results"):
        state["cards"] = out["results"]
    elif name == "get_diamond" and "error" not in out and not state["cards"]:
        state["cards"] = [out]


# --------------------------------------------------------------------------- Anthropic

_anthropic_client_obj = None


def _anthropic_client():
    global _anthropic_client_obj
    if _anthropic_client_obj is None:
        if not os.environ.get("ANTHROPIC_API_KEY"):
            raise HTTPException(503, "Chat is not configured (missing ANTHROPIC_API_KEY).")
        import anthropic
        _anthropic_client_obj = anthropic.Anthropic()
    return _anthropic_client_obj


def _chat_anthropic(turns: list[dict], state: dict) -> str:
    import anthropic
    client = _anthropic_client()
    messages = list(turns)
    try:
        for _ in range(MAX_TOOL_ROUNDS):
            resp = client.messages.create(
                model=ANTHROPIC_MODEL, max_tokens=1024, system=SYSTEM_PROMPT, tools=TOOLS, messages=messages,
            )
            if resp.stop_reason != "tool_use":
                return "".join(b.text for b in resp.content if b.type == "text").strip() or FALLBACK_REPLY
            messages.append({"role": "assistant", "content": resp.content})
            results = []
            for block in resp.content:
                if block.type != "tool_use":
                    continue
                out = run_tool(block.name, block.input or {}, state.get("customer"))
                _absorb(state, block.name, out)
                results.append({"type": "tool_result", "tool_use_id": block.id, "content": json.dumps(out, default=str)})
            messages.append({"role": "user", "content": results})
        return TOO_MANY_STEPS
    except anthropic.APIError:
        raise HTTPException(502, "The assistant is temporarily unavailable. Please try again shortly.")


# --------------------------------------------------------------------------- Gemini

GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
_GEMINI_SCHEMA_KEYS = {"type", "description", "enum", "items", "properties", "required"}


def _gemini_schema(s):
    """Convert an input schema to the subset Gemini accepts (uppercase types, no extra keywords)."""
    if not isinstance(s, dict):
        return s
    out = {}
    for k, v in s.items():
        if k not in _GEMINI_SCHEMA_KEYS:
            continue
        if k == "type":
            out[k] = str(v).upper()
        elif k == "properties":
            out[k] = {pk: _gemini_schema(pv) for pk, pv in v.items()}
        elif k == "items":
            out[k] = _gemini_schema(v)
        else:
            out[k] = v
    return out


def _gemini_tools() -> list[dict]:
    decls = []
    for t in TOOLS:
        d = {"name": t["name"], "description": t["description"], "parameters": _gemini_schema(t["input_schema"])}
        decls.append(d)
    return decls


def _gemini_post(body: dict) -> dict:
    key = os.environ.get("GEMINI_API_KEY", "")
    if not key:
        raise HTTPException(503, "Chat is not configured (missing GEMINI_API_KEY).")
    url = GEMINI_URL.format(model=GEMINI_MODEL)
    try:
        r = httpx.post(url, headers={"x-goog-api-key": key, "content-type": "application/json"}, json=body, timeout=60)
    except httpx.HTTPError:
        raise HTTPException(502, "The assistant is temporarily unavailable. Please try again shortly.")
    if r.status_code == 429:
        raise HTTPException(429, "The assistant is busy right now. Please try again in a minute.")
    if r.status_code >= 400:
        # Full detail goes to the server log; the visitor gets a plain message.
        print(f"gemini error {r.status_code}: {r.text[:500]}", flush=True)
        raise HTTPException(502, "The assistant is temporarily unavailable. Please try again shortly.")
    return r.json()


def _chat_gemini(turns: list[dict], state: dict) -> str:
    contents = [
        {"role": "model" if m["role"] == "assistant" else "user", "parts": [{"text": m["content"]}]}
        for m in turns
    ]
    tools = [{"functionDeclarations": _gemini_tools()}]
    for _ in range(MAX_TOOL_ROUNDS):
        body = {
            "systemInstruction": {"parts": [{"text": SYSTEM_PROMPT}]},
            "contents": contents,
            "tools": tools,
            "generationConfig": {"maxOutputTokens": 1024, "temperature": 0.3},
        }
        data = _gemini_post(body)
        candidates = data.get("candidates") or []
        content = (candidates[0].get("content") if candidates else None) or {}
        parts = content.get("parts") or []
        calls = [p["functionCall"] for p in parts if "functionCall" in p]
        if not calls:
            text = "".join(p.get("text", "") for p in parts if not p.get("thought")).strip()
            return text or FALLBACK_REPLY
        # Keep the model's turn exactly as returned, including any thought signatures it needs back.
        contents.append(content)
        responses = []
        for c in calls:
            name = c.get("name", "")
            out = run_tool(name, c.get("args") or {}, state.get("customer"))
            _absorb(state, name, out)
            responses.append({"functionResponse": {"name": name, "response": {"result": out}}})
        contents.append({"role": "user", "parts": responses})
    return TOO_MANY_STEPS


# --------------------------------------------------------------------------- web app

app = FastAPI(title="Nice Diamonds inventory chatbot")
_origins = [o.strip() for o in os.environ.get("ALLOWED_ORIGINS", "").split(",") if o.strip()]
if _origins:
    app.add_middleware(CORSMiddleware, allow_origins=_origins, allow_methods=["POST", "GET"],
                       allow_headers=["Content-Type", "Authorization"])

_hits: dict[str, collections.deque] = collections.defaultdict(collections.deque)
_limit_lock = threading.Lock()
_day = {"date": None, "count": 0}


def check_rate(ip: str) -> None:
    now = time.time()
    with _limit_lock:
        q = _hits[ip]
        while q and now - q[0] > 60:
            q.popleft()
        if len(q) >= RATE_LIMIT:
            raise HTTPException(429, "Too many messages. Please wait a minute and try again.")
        q.append(now)


def check_daily() -> None:
    today = datetime.now(timezone.utc).date().isoformat()
    with _limit_lock:
        if _day["date"] != today:
            _day.update(date=today, count=0)
        if _day["count"] >= DAILY_LIMIT:
            raise HTTPException(429, "The chat has reached its daily limit. Please contact Nice Diamonds directly.")
        _day["count"] += 1


def _b64u(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64u_decode(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _token_payload(token: str) -> dict | None:
    """Token format: base64url(JSON {"exp": unix seconds, optional customer fields}) + "." + base64url(HMAC-SHA256 of that part)."""
    try:
        payload_b64, sig = token.split(".", 1)
        expected = _b64u(hmac.new(WIDGET_SECRET.encode(), payload_b64.encode(), hashlib.sha256).digest())
        if not hmac.compare_digest(expected, sig):
            return None
        payload = json.loads(_b64u_decode(payload_b64))
        if float(payload.get("exp", 0)) <= time.time():
            return None
        return payload
    except Exception:
        return None


def verify_widget_token(token: str) -> bool:
    return _token_payload(token) is not None


def check_access(request: Request) -> dict:
    """Returns the signed-in customer's details from the token (name, company, email, phone)."""
    if not WIDGET_SECRET:
        return {}  # open mode, for local testing only
    auth = request.headers.get("authorization", "")
    token = auth[7:] if auth.startswith("Bearer ") else ""
    payload = _token_payload(token) if token else None
    if payload is None:
        raise HTTPException(401, "Your session has expired. Sign in again, then refresh the page.")
    return {k: str(payload.get(k, ""))[:200] for k in ("name", "company", "email", "phone")}


class Msg(BaseModel):
    role: str
    content: str


class ChatIn(BaseModel):
    messages: list[Msg]


def clean_history(msgs: list[Msg]) -> list[dict]:
    out: list[dict] = []
    for m in msgs[-MAX_HISTORY:]:
        if m.role not in ("user", "assistant") or not m.content.strip():
            continue
        text = m.content.strip()[:MAX_MSG_CHARS]
        if out and out[-1]["role"] == m.role:
            out[-1]["content"] += "\n" + text
        else:
            out.append({"role": m.role, "content": text})
    while out and out[0]["role"] != "user":
        out.pop(0)
    if not out or out[-1]["role"] != "user":
        raise HTTPException(400, "Send at least one user message.")
    return out


@app.get("/health")
def health():
    return {"ok": True, "stones": int(len(inv.INV)), "provider": PROVIDER,
            "model": GEMINI_MODEL if PROVIDER == "gemini" else ANTHROPIC_MODEL,
            "prices_shown": inv.SHOW_PRICES, "login_required": bool(WIDGET_SECRET)}


_share_hits: dict[str, collections.deque] = collections.defaultdict(collections.deque)


def check_share(ip: str) -> None:
    """At most 5 emailed result sets per visitor per hour."""
    now = time.time()
    q = _share_hits[ip]
    while q and now - q[0] > 3600:
        q.popleft()
    if len(q) >= 5:
        raise HTTPException(429, "You've emailed several results in the last hour. Please try again later.")
    q.append(now)


def send_mail(to: str, cc: list, subject: str, text: str, html_body: str) -> None:
    """Send one email in the background using whichever sender is configured (Brevo, SendGrid, or SMTP)."""
    def deliver() -> None:
        try:
            brevo_key = os.environ.get("BREVO_API_KEY", "")
            sg_key = os.environ.get("SENDGRID_API_KEY", "")
            if brevo_key:
                payload = {
                    "sender": {"email": os.environ.get("BREVO_FROM", SALES_EMAIL), "name": "Nice Diamonds"},
                    "to": [{"email": to}], "cc": [{"email": c} for c in cc],
                    "subject": subject, "textContent": text, "htmlContent": html_body,
                }
                r = httpx.post("https://api.brevo.com/v3/smtp/email", json=payload, timeout=30,
                               headers={"api-key": brevo_key, "accept": "application/json"})
                print("results email sent (Brevo)" if r.status_code in (200, 201, 202)
                      else f"results email failed (Brevo {r.status_code}): {r.text[:300]}", flush=True)
            elif sg_key:
                payload = {
                    "personalizations": [{"to": [{"email": to}], "cc": [{"email": c} for c in cc]}],
                    "from": {"email": os.environ.get("SENDGRID_FROM", SALES_EMAIL)},
                    "subject": subject,
                    "content": [{"type": "text/plain", "value": text}, {"type": "text/html", "value": html_body}],
                }
                r = httpx.post("https://api.sendgrid.com/v3/mail/send", json=payload, timeout=30,
                               headers={"Authorization": "Bearer " + sg_key})
                print("results email sent (SendGrid)" if r.status_code in (200, 202)
                      else f"results email failed (SendGrid {r.status_code}): {r.text[:300]}", flush=True)
            else:
                import smtplib
                from email.message import EmailMessage
                host = os.environ.get("SMTP_HOST", "")
                if not host:
                    print("results email not sent: no BREVO_API_KEY, SENDGRID_API_KEY or SMTP_HOST set", flush=True)
                    return
                msg = EmailMessage()
                msg["Subject"] = subject
                msg["From"] = os.environ.get("SMTP_FROM", SALES_EMAIL)
                msg["To"] = to
                if cc:
                    msg["Cc"] = ", ".join(cc)
                msg.set_content(text)
                msg.add_alternative(html_body, subtype="html")
                with smtplib.SMTP(host, int(os.environ.get("SMTP_PORT", "587")), timeout=30) as s:
                    s.starttls()
                    if os.environ.get("SMTP_USER"):
                        s.login(os.environ["SMTP_USER"], os.environ.get("SMTP_PASSWORD", ""))
                    s.send_message(msg)
                print("results email sent (SMTP)", flush=True)
        except Exception as e:
            print(f"results email failed: {type(e).__name__}: {e}", flush=True)

    threading.Thread(target=deliver, daemon=True).start()


EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class ShareIn(BaseModel):
    email: str
    stock_numbers: list[str]
    summary: str | None = None  # the chat's written answer, as the customer saw it


@app.post("/api/share")
def share(body: ShareIn, request: Request):
    """Emails the stones shown in the chat (photos, videos, specs, quoted prices) to a recipient."""
    check_access(request)
    check_share(request.client.host if request.client else "unknown")
    to = (body.email or "").strip()[:160]
    if not EMAIL_RE.match(to):
        raise HTTPException(400, "That email address doesn't look right. Please check it and try again.")
    stocks = [s for s in (str(x).strip() for x in body.stock_numbers[:20]) if s in inv._BY_STOCK]
    if not stocks:
        raise HTTPException(400, "There are no stones to send.")

    text_parts, html_parts = [], []
    for s_no in stocks:
        d = inv.get_diamond(s_no)  # same fields, and the same quoted prices, as the card in the chat
        title = f"{d.get('carat')} ct {d.get('shape')}"
        sub = " \u00b7 ".join(str(x) for x in [d.get("color"), d.get("clarity")] if x)
        badges = []
        if d.get("treatments"):
            badges.append(f"Treatment: {d['treatments']}")
        if d.get("lab"):
            badges.append(f"Lab: {d['lab']}")
        if d.get("pair_with_stock_number"):
            badges.append("Pair (sold together)" if d.get("pair_separable") is False else "Pair")
        if d.get("cut_grade"):
            badges.append(f"Cut: {d['cut_grade']}")
        price = ""
        if d.get("total_price") is not None:
            price = f"${d['total_price']:,.2f}  ${d.get('price_per_carat', 0):,.2f}/ct"
        links = []
        photo = d.get("image_url") or ""
        if photo.lower().startswith(("http://", "https://")):
            links.append(("Photo", photo))
        video = (d.get("video_url") or "").replace("/embed/", "/watch?v=")
        if video.lower().startswith(("http://", "https://")):
            links.append(("Video", video))
        cert = d.get("certificate_image_url") or ""
        if cert.lower().startswith(("http://", "https://")):
            links.append(("Certificate", cert))

        lines = [title, sub, f"{d['measurements_mm']} mm" if d.get("measurements_mm") else "",
                 " | ".join(badges), price, f"Stock #{s_no}"]
        text_parts.append("\n".join(x for x in lines if x) + "\n" +
                          "\n".join(f"{label}: {url}" for label, url in links) + "\n")

        photo_html = (f'<a href="{hesc(photo)}"><img src="{hesc(photo)}" alt="Stock {hesc(s_no)}" width="260" '
                      f'style="display:block;max-width:100%;border-radius:8px 8px 0 0"></a>') if photo.lower().startswith(("http://", "https://")) else ""
        badge_html = "".join(f"<span style='display:inline-block;font-size:11px;padding:2px 7px;margin:0 4px 4px 0;"
                             f"border:1px solid #e4e7ec;border-radius:999px;background:#f5f6f8;color:#3b4658'>{hesc(b)}</span>"
                             for b in badges)
        link_html = " &middot; ".join(f'<a href="{hesc(u)}" style="color:#16202f">{hesc(l)}</a>' for l, u in links)
        html_parts.append(
            "<div style='border:1px solid #e4e7ec;border-radius:12px;max-width:300px;margin:0 0 14px;overflow:hidden'>"
            f"{photo_html}<div style='padding:11px 12px'>"
            f"<div style='font-size:16px;font-weight:650'>{hesc(title)}</div>"
            f"<div style='font-size:13px;color:#3b4658;margin-top:2px'>{hesc(sub)}</div>"
            + (f"<div style='font-size:12px;color:#6b7585;margin-top:2px'>{hesc(d['measurements_mm'])} mm</div>" if d.get("measurements_mm") else "")
            + f"<div style='margin-top:6px'>{badge_html}</div>"
            f"<div style='font-size:16px;font-weight:700;margin-top:4px'>{hesc(price)}</div>"
            f"<div style='font-size:12px;color:#6b7585;margin-top:2px'>Stock #{hesc(s_no)}</div>"
            f"<div style='font-size:13px;margin-top:6px'>{link_html}</div></div></div>")

    summary = (body.summary or "").strip()[:3000]
    footer = "Availability and prices are subject to confirmation by our team."
    text = (summary + "\n\n" if summary else "") + "\n".join(text_parts) + "\n" + footer
    html_body = ("<div style='font-family:Arial,sans-serif;max-width:640px'>"
                 + (f"<p style='white-space:pre-line'>{hesc(summary)}</p>" if summary else "")
                 + "".join(html_parts) + f"<p style='color:#6b7585;font-size:12px'>{hesc(footer)}</p></div>")
    send_mail(to, [SALES_EMAIL], "Diamonds from Nice Diamonds", text, html_body)
    return {"ok": True, "message": f"The {len(stocks)} stone(s) are being emailed to {to}."}


class HoldIn(BaseModel):
    stock_number: str
    name: str | None = None
    company: str | None = None
    email: str | None = None
    phone: str | None = None


@app.post("/api/hold")
def hold(body: HoldIn, request: Request):
    """One-click hold request from a stone card. Uses the signed-in customer's details;
    if the login has none, the customer can type them in (manual fallback)."""
    customer = check_access(request)
    check_rate(request.client.host if request.client else "unknown")
    stock = (body.stock_number or "").strip()[:40]
    if not stock:
        raise HTTPException(400, "Missing stock number.")
    for key in ("name", "company", "email", "phone"):
        typed = (getattr(body, key) or "").strip()[:200]
        if typed and not customer.get(key):
            customer[key] = typed
    if customer.get("email") and "@" not in customer["email"]:
        raise HTTPException(400, "That email address doesn't look right. Please check it and try again.")
    if not customer.get("name") or not (customer.get("email") or customer.get("phone")):
        raise HTTPException(400, detail={
            "code": "need_details",
            "message": "Please enter your name and an email or phone number.",
        })
    out = run_tool("request_quote_or_hold", {"stock_numbers": [stock], "request_type": "hold"}, customer)
    if "error" in out:
        raise HTTPException(400, out["error"])
    listed = " and ".join(f"#{s}" for s in inv.expand_pairs([stock]))
    return {"ok": True, "message": f"Hold request sent to our sales team for stock {listed}. They will confirm with you shortly."}


@app.post("/api/chat")
def chat(body: ChatIn, request: Request):
    customer = check_access(request)
    check_rate(request.client.host if request.client else "unknown")
    check_daily()
    turns = clean_history(body.messages)
    state = {"cards": [], "customer": customer}
    if PROVIDER == "gemini":
        reply = _chat_gemini(turns, state)
    elif PROVIDER == "anthropic":
        reply = _chat_anthropic(turns, state)
    else:
        raise HTTPException(500, f"Unknown LLM_PROVIDER '{PROVIDER}'. Use gemini or anthropic.")
    return {"reply": reply, "cards": state["cards"]}


# --------------------------------------------------------------------------- inventory upload (laptop push)

UPLOAD_MAX_BYTES = int(os.environ.get("INVENTORY_UPLOAD_MAX_MB", "25")) * 1024 * 1024
_upload_lock = threading.Lock()
STALE_MINUTES = int(os.environ.get("INVENTORY_STALE_MINUTES", "180"))
_now_iso = lambda: datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _file_sha(path) -> str | None:
    try:
        return hashlib.sha256(Path(path).read_bytes()).hexdigest()
    except OSError:
        return None


# What the chatbot holds right now. sha256 is of the exact bytes in use, including after a restart,
# so the laptop can tell whether this server still has the current file.
_upload_state: dict = {
    "sha256": _file_sha(inv.LOADED_FROM),
    "source": "starter file" if inv.LOADED_FROM == str(inv.CSV_PATH) else "last good copy",
    "loaded_at": _now_iso(), "last_upload": None, "last_result": None, "last_checkin": None,
}


def _require_upload_token(request: Request) -> None:
    if not os.environ.get("INVENTORY_UPLOAD_TOKEN"):
        raise HTTPException(503, "Uploads are disabled: INVENTORY_UPLOAD_TOKEN is not set on the server.")
    got = request.headers.get("authorization", "")
    if not (got.startswith("Bearer ") and hmac.compare_digest(got[7:], os.environ["INVENTORY_UPLOAD_TOKEN"])):
        raise HTTPException(401, "Invalid upload token.")


def _minutes_since(iso: str | None) -> float | None:
    if not iso:
        return None
    return round((time.time() - datetime.strptime(iso, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp()) / 60, 1)


@app.get("/api/inventory/status")
def inventory_status():
    """Public: what the chatbot holds and how fresh it is. No file contents."""
    since_checkin = _minutes_since(_upload_state["last_checkin"])
    return {
        **_upload_state, "rows": int(len(inv.INV)),
        "ftp_pull": {"enabled": bool(FTP_CFG["host"]), "interval_minutes": FTP_CFG["interval_minutes"], **_ftp_status},
        "minutes_since_checkin": since_checkin,
        "stale": since_checkin is None or since_checkin > STALE_MINUTES,
        "stale_after_minutes": STALE_MINUTES,
    }


@app.post("/api/inventory/checkin")
async def inventory_checkin(request: Request):
    """The laptop reports after every run, even when nothing changed, so a broken laptop shows up as stale."""
    _require_upload_token(request)
    _upload_state["last_checkin"] = _now_iso()
    return {"ok": True, "rows": int(len(inv.INV))}


@app.post("/api/inventory/upload")
async def inventory_upload(request: Request):
    """Replace the inventory with the CSV in the request body. Used by the laptop push script."""
    _require_upload_token(request)
    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > UPLOAD_MAX_BYTES:
        raise HTTPException(413, "File too large.")
    data = await request.body()
    if not data:
        raise HTTPException(400, "Empty file.")
    if len(data) > UPLOAD_MAX_BYTES:
        raise HTTPException(413, "File too large.")

    digest = hashlib.sha256(data).hexdigest()
    with _upload_lock:
        if digest == _upload_state["sha256"]:
            _upload_state["last_result"] = "unchanged"
            return {"result": "unchanged", "rows": int(len(inv.INV))}

        cache = inv.CACHE_PATH
        cache.parent.mkdir(parents=True, exist_ok=True)
        tmp = cache.with_name(cache.name + ".incoming")
        tmp.write_bytes(data)
        try:
            info = inv.reload_from(tmp)  # validates; on failure the old data stays in place
        except inv.InventoryError as e:
            tmp.unlink(missing_ok=True)
            _upload_state["last_result"] = f"rejected: {e}"
            raise HTTPException(422, f"File rejected, still serving the previous data: {e}")
        os.replace(tmp, cache)  # the good file becomes the copy used after a restart
        inv.LOADED_FROM = str(cache)
        _upload_state.update(last_upload=_now_iso(), last_result="updated", sha256=digest, source="uploaded")
    return {"result": "updated", "rows": info["rows"], "dropped_rows": info["dropped_rows"]}


# --------------------------------------------------------------------------- pull from FTP (optional)
# If INVENTORY_FTP_HOST is set, the chatbot checks the FTP file itself every few minutes.
# Your FTP host must allow the chatbot's outgoing address (see /api/inventory/outbound-ip).

FTP_CFG = {
    "host": os.environ.get("INVENTORY_FTP_HOST", "").strip(),
    "port": int(os.environ.get("INVENTORY_FTP_PORT", "21")),
    "user": os.environ.get("INVENTORY_FTP_USER", ""),
    "password": os.environ.get("INVENTORY_FTP_PASSWORD", ""),
    "file": os.environ.get("INVENTORY_FTP_FILE", ""),
    "encryption": os.environ.get("INVENTORY_FTP_ENCRYPTION", "explicit").strip().lower(),
    "tls_verify": os.environ.get("INVENTORY_FTP_TLS_VERIFY", "1").strip().lower() not in ("0", "false", "no"),
    "interval_minutes": float(os.environ.get("INVENTORY_FTP_INTERVAL_MINUTES", "10")),
    "min_file_age": int(os.environ.get("INVENTORY_FTP_MIN_FILE_AGE_SECONDS", "60")),
}
_ftp_status: dict = {"last_check": None, "last_result": None, "last_error": None, "remote_modified": None}
_outbound: dict = {"ip": None}


def _ftp_done(result: str, error: str | None = None) -> str:
    _ftp_status.update(last_check=_now_iso(), last_result=result, last_error=error)
    if result in ("updated", "unchanged", "waiting"):
        _upload_state["last_checkin"] = _now_iso()  # the chatbot reached the FTP file and checked it
    return result


class _SessionReuseFTP_TLS(ftplib.FTP_TLS):
    """Reuse the control connection's TLS session for file transfers.
    Many FTPS servers (FileZilla Server, vsftpd, ProFTPD) require this. Without it,
    the download stops partway with SSLEOFError even though login works."""

    def ntransfercmd(self, cmd, rest=None):
        conn, size = ftplib.FTP.ntransfercmd(self, cmd, rest)
        if self._prot_p:
            conn = self.context.wrap_socket(conn, server_hostname=self.host, session=self.sock.session)
        return conn, size


def pull_from_ftp() -> str:
    """One check of the FTP file. Returns updated | unchanged | waiting | rejected | error | disabled."""
    import ftplib
    import ssl
    c = FTP_CFG
    if not c["host"]:
        return "disabled"
    if not c["file"]:
        return _ftp_done("error", "INVENTORY_FTP_FILE is not set")

    def redact(text: str) -> str:
        return text.replace(c["password"], "***") if c["password"] else text

    data = b""
    try:
        if c["encryption"] == "explicit":
            ctx = ssl.create_default_context()
            if not c["tls_verify"]:
                ctx.check_hostname = False
                ctx.verify_mode = ssl.CERT_NONE
            ftp = _SessionReuseFTP_TLS(context=ctx, timeout=60)
        else:
            ftp = ftplib.FTP(timeout=60)
        try:
            ftp.connect(c["host"], c["port"])
            if isinstance(ftp, ftplib.FTP_TLS):
                ftp.auth()
            ftp.login(c["user"], c["password"])
            if isinstance(ftp, ftplib.FTP_TLS):
                ftp.prot_p()
            ftp.voidcmd("TYPE I")
            ftp.set_pasv(True)
            try:
                size = ftp.size(c["file"])
            except ftplib.all_errors:
                size = None
            try:
                stamp = ftp.voidcmd("MDTM " + c["file"]).split()[1][:14]
                modified = datetime.strptime(stamp, "%Y%m%d%H%M%S").replace(tzinfo=timezone.utc).timestamp()
            except (ftplib.all_errors, ValueError, IndexError):
                modified = None
            _ftp_status["remote_modified"] = _iso_or_none(modified)
            if modified is not None and time.time() - modified < c["min_file_age"]:
                return _ftp_done("waiting")
            buf = io.BytesIO()
            ftp.retrbinary("RETR " + c["file"], buf.write)
            data = buf.getvalue()
        finally:
            try:
                ftp.quit()
            except Exception:
                pass
    except Exception as e:
        return _ftp_done("error", redact(f"{type(e).__name__}: {e}"))

    if not data:
        return _ftp_done("error", "the FTP file is empty")
    if size is not None and len(data) != size:
        return _ftp_done("error", f"incomplete download: got {len(data)} of {size} bytes")

    digest = hashlib.sha256(data).hexdigest()
    with _upload_lock:
        if digest == _upload_state["sha256"]:
            return _ftp_done("unchanged")
        cache = inv.CACHE_PATH
        cache.parent.mkdir(parents=True, exist_ok=True)
        tmp = cache.with_name(cache.name + ".ftp")
        tmp.write_bytes(data)
        try:
            inv.reload_from(tmp)  # validates; on failure the current data stays
        except inv.InventoryError as e:
            tmp.unlink(missing_ok=True)
            return _ftp_done("rejected", f"new FTP file rejected, still serving previous data: {e}")
        os.replace(tmp, cache)
        inv.LOADED_FROM = str(cache)
        _upload_state.update(sha256=digest, source="ftp", last_upload=_now_iso(), last_result="updated")
    return _ftp_done("updated")


def _iso_or_none(ts):
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if ts else None


def _ftp_loop() -> None:
    while True:
        try:
            pull_from_ftp()
        except Exception as e:  # never let the loop die
            _ftp_done("error", f"{type(e).__name__}: {e}")
        time.sleep(max(60.0, FTP_CFG["interval_minutes"] * 60))


if FTP_CFG["host"]:
    threading.Thread(target=_ftp_loop, name="ftp-pull", daemon=True).start()


@app.get("/api/inventory/outbound-ip")
def outbound_ip():
    """The address the chatbot connects from. Give this to your FTP host so they can allow it."""
    if not _outbound["ip"]:
        try:
            _outbound["ip"] = httpx.get("https://api.ipify.org", timeout=10).text.strip()
        except httpx.HTTPError:
            raise HTTPException(502, "Could not look up the outgoing address. Check the hosting provider's dashboard.")
    return {"outbound_ip": _outbound["ip"], "give_this_to_your_ftp_host": True}


@app.get("/")
def home():
    return FileResponse(STATIC_DIR / "demo.html")


app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.get("/widget.js")
def widget():
    return FileResponse(STATIC_DIR / "widget.js", media_type="application/javascript")
