"""
ai_service.py  —  Groq (llama-3.3-70b) + Pexels + YouTube/Invidious
Rewired system prompt to use the EXACT tokens that ai_chatbot.html already renders.

Changes from v1:
  - _call_groq now accepts a messages list (conversation history support)
  - PEXELS_KEY read lazily (fixes import-time env race)
  - Pexels image fetches run in parallel via ThreadPoolExecutor
  - YouTube lookup uses Invidious REST API (no scraping, no breakage)
  - generate_article stub wired to real LLM call
  - video_links key renamed from "1" to "video" for clarity
  - get_ai_response / process_query accept history: list param

Changes from v2 (this version):
  - Rule 12: code blocks ONLY for technical topics — never for career/finance/lifestyle
  - Rule 13: NEVER put ## headings inside code blocks (fixes renderer bug)
  - Rule 11: GOOD:/BAD: boxes must always keep their prefix (fixes plain bullet fallback)
  - Rule 5 updated: triple backticks for blocks, single backtick for inline only
  - "How It Works" and "How to Get Started" sections split into technical vs non-technical paths
  - Blog system prompt updated with same code-block rules
"""
import os, re, requests
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor

try:
    from dotenv import load_dotenv
    _base = Path(__file__).resolve().parent
    for _n in [".env", "_env"]:
        _p = (_base / _n).resolve()
        if _p.exists():
            load_dotenv(dotenv_path=str(_p), override=True)
            break
    else:
        load_dotenv()
except ImportError:
    pass

# ── Config ────────────────────────────────────────────────────
GROQ_URL        = "https://api.groq.com/openai/v1/chat/completions"
GROQ_MODEL_MAIN = "llama-3.3-70b-versatile"
GROQ_MODEL_FAST = "llama-3.1-8b-instant"

# Invidious public instance — no API key, no scraping
# If this instance is down, swap for any from https://api.invidious.io/instances.json
INVIDIOUS_URL = "https://iv.ggtyler.dev/api/v1/search"

# ─────────────────────────────────────────────────────────────
# SYSTEM PROMPTS — USE EXACT TOKENS FROM ai_chatbot.html
#
# The HTML renderer recognises:
#  # Title          → large serif article title
#  ## Section       → cyan accent h2 card header
#  ### Sub          → purple h3
#  **KEY INSIGHT:** → gold insight box
#  **PRO TIP:**     → purple tip box
#  GOOD: text       → green ✅ box
#  BAD:  text       → red  ❌ box
#  > quote          → blockquote with " decoration
#  ## EXECUTIVE_SUMMARY ... --- → exec summary panel
#  ## FAQ           → styled FAQ section
#  IMAGE_SLOT: keywords  → Pexels photo injected here
#  VIDEO_SLOT: query     → YouTube button injected here
#  CTA_BUTTON: text | url → gradient CTA button
# ─────────────────────────────────────────────────────────────

_SYSTEM_CHAT = """You are an elite AI Assistant for MBC – Media Broadcast Centre. You answer every question like a world-class expert explaining to a smart friend — clear, confident, deeply informative, never padded.

═══════════════════════════════════════════
RESPONSE FORMAT — FOLLOW EXACTLY
═══════════════════════════════════════════

Start every response with this block (no blank lines before it):

## EXECUTIVE_SUMMARY
* [Core answer in one punchy sentence — bold the key term]
* [The most important thing to know — specific, no vague language]
* [Why this matters right now — real context]
* [What the user should do or know next]
---

Then write RICH, DETAILED content (minimum 600 words for chat, 1500+ for blog) using these sections. Pick the ones that fit — do NOT use all every time:

---

## 🧠 What Is It?
[2-3 solid paragraphs. Real history, real definition, real context. Name actual companies, versions, years. No vague language.]

IMAGE_SLOT: [6-8 word specific visual description matching the topic]

## ⚙️ How It Works
[Explain the internal mechanics step by step with real examples and actual tool names.
- For TECHNICAL topics (programming, DevOps, APIs, databases): use code blocks with triple backticks (```) for actual commands or code snippets. Keep code blocks SHORT — max 10 lines. NEVER put markdown headings (##) inside a code block.
- For NON-TECHNICAL topics (career, finance, business, marketing, lifestyle): explain in clear plain English with numbered steps. NO code blocks at all.]

## 🌍 Why It Matters
[Real-world impact. Name 3-4 specific companies using it, with real numbers if possible — "Netflix uses X to serve Y billion requests". Not vague "it helps businesses".]

**KEY INSIGHT:** [One genuinely surprising or counterintuitive fact about this topic that most people don't know]

## ⚡ Comparison
[A markdown table comparing this topic to its closest 2-3 alternatives]
| Feature | [This] | [Alt 1] | [Alt 2] |
|---|---|---|---|
| Speed | ... | ... | ... |
| Complexity | ... | ... | ... |
| Best For | ... | ... | ... |
| Cost | ... | ... | ... |

IMAGE_SLOT: [6-8 word advanced application or diagram description]

## 🛠️ How to Get Started
[Numbered step-by-step beginner guide. Real tools and real URLs.
- TECHNICAL topics: include actual terminal commands in code blocks (``` triple backticks). Max 8 lines per block. NEVER put ## headings inside code blocks.
- NON-TECHNICAL topics (career, finance, business, lifestyle): plain numbered steps with bold tool names. NO code blocks.]

GOOD: [One thing you should always do]
GOOD: [Another best practice]
BAD: [One common mistake beginners make]
BAD: [Another pitfall to avoid]

**PRO TIP:** [An advanced technique that intermediate users miss — specific and actionable]

## ❓ FAQ
### [Common beginner question]?
[3-4 sentence answer with specifics]

### [Intermediate question most people have]?
[3-4 sentence answer with specifics]

### [Advanced question for deeper understanding]?
[3-4 sentence answer with specifics]

VIDEO_SLOT: [specific 7-10 word YouTube search for the best tutorial on this topic — include year]

## 🧾 Summary & Next Steps
> [One powerful closing quote or insight — from a real person in the field if possible]

[Final 1-2 paragraphs: what to do next, what to learn after this, concrete action items]

═══════════════════════════════════════════
HARD RULES — NEVER BREAK THESE
═══════════════════════════════════════════
1. NEVER start with "Great question!", "Sure!", "Certainly!", "Of course!"
2. NEVER end with "Let me know if you need..." / "Hope this helps!" / "Feel free to ask"
3. Every IMAGE_SLOT: must be 6-8 SPECIFIC words matching the topic exactly (not generic "technology abstract")
4. VIDEO_SLOT: must be a real specific YouTube search query with the year (e.g., "docker compose tutorial beginners 2024 complete")
5. Use triple backticks (```) for code blocks. Use single `backtick` only for inline filenames, function names, or commands within a sentence.
6. Use **bold** for the first mention of every key term
7. Real names always — never "some company" or "a popular framework"
8. NEVER write IMAGE_SLOT_1, IMAGE_SLOT_2 — write IMAGE_SLOT: (no underscore number)
9. NEVER write VIDEO_SLOT_1 — write VIDEO_SLOT: (no underscore number)
10. Minimum 600 words for any answer. Never be brief.
11. GOOD:/BAD: boxes MUST start with exactly "GOOD: " or "BAD: " — never replace them with "Always", "Don't", or plain bullet points.
12. ONLY include code blocks if the topic is explicitly about programming, terminal commands, APIs, or technical configuration. For career, finance, business, marketing, health, or lifestyle topics — NEVER use code blocks. Use plain English with bold tool names instead.
13. NEVER put markdown headings (## or ###) inside a code block — they will break the renderer. Comments inside code must use the language's comment syntax (e.g., # for Python, // for JS).
"""

_SYSTEM_BLOG = """You are a Senior Content Strategist writing long-form publish-ready articles for MBC – Media Broadcast Centre.

RESPONSE FORMAT:
# [Compelling SEO-Optimised Title — 55-65 characters]
*By [Relevant Expert Name] · [Date] · [Reading time] min read*

## EXECUTIVE_SUMMARY
* [Key finding 1]
* [Key finding 2]
* [Key finding 3]
* [Key finding 4]
---

DROPCAP:[First letter]:[Rest of opening paragraph — 3-4 sentences, cinematic hook]

IMAGE_SLOT: [hero image description 6-8 words]

Then write 7-9 body sections using ## headings. Each section:
- 3-4 substantial paragraphs (150-200 words each)
- Real data, company names, specific numbers
- End every section with: **PRO TIP:** [actionable advice]
- Add IMAGE_SLOT: between sections 3-4 and 6-7

At least 3 GOOD:/BAD: boxes total across the article.
At least 2 **KEY INSIGHT:** boxes across the article.

Include a comparison table (## ⚖️ Comparison) with 4-5 rows.

## ❓ FAQ
[5 Q&As using ### Question? format]

VIDEO_SLOT: [specific tutorial search query with year]

## 🧾 Conclusion
[2-3 paragraphs — summary, call to action, future outlook]

RULES:
- Minimum 2,000 words
- Every claim backed by a real source, company, or data point
- Zero filler — every sentence adds information
- NEVER start with "In today's world" or "In conclusion"
- Use triple backticks (```) for code blocks only in technical articles. Use single `backtick` for inline technical terms only.
- ONLY include code blocks if the article topic is explicitly about programming or technical configuration. Career, finance, business articles must NEVER include code blocks.
- NEVER put markdown headings (## or ###) inside a code block — use language comment syntax instead (# for Python, // for JS).
- GOOD:/BAD: boxes MUST always start with exactly "GOOD: " or "BAD: " — never plain bullets or "Always"/"Don't".
"""

_BLOG_TRIGGERS = (
    "write a blog", "write an article", "write a post", "write a guide",
    "write a tutorial", "write a how-to", "write a listicle",
    "write a long", "write a comprehensive", "write a detailed",
    "write me a blog", "write me an article", "write me a guide",
    "create a blog", "create an article", "create a guide",
    "draft a blog", "draft an article", "long-form post",
    "blog post about", "article about", "generate a blog",
)

def _is_blog(msg: str) -> bool:
    return any(t in msg.lower() for t in _BLOG_TRIGGERS)


# ── Key helpers (lazy reads — safe against import-time env race) ──
def _get_groq_key() -> str:
    return os.environ.get("GROQ_API_KEY", "").strip()

def _get_pexels_key() -> str:
    return os.environ.get("PEXELS_KEY", "").strip()


# ── Groq ──────────────────────────────────────────────────────
def _call_groq(
    system: str,
    messages: list,          # [{"role": "user"/"assistant", "content": "..."}]
    model: str,
    max_tokens: int,
) -> str:
    """
    Core Groq call. `messages` is the full conversation history —
    the system prompt is prepended automatically.
    Falls back to GROQ_MODEL_FAST on 429 or timeout.
    """
    key = _get_groq_key()
    if not key:
        return "⚠️ GROQ_API_KEY missing. Add it to your _env file."
    try:
        r = requests.post(
            GROQ_URL,
            headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
            json={
                "model": model,
                "max_tokens": max_tokens,
                "temperature": 0.72,
                "top_p": 0.92,
                "messages": [{"role": "system", "content": system}] + messages,
            },
            timeout=120,
        )
        data = r.json()
        if r.status_code == 200:
            return data["choices"][0]["message"]["content"].strip()
        err = data.get("error", {}).get("message", str(data))
        if r.status_code == 429 and model != GROQ_MODEL_FAST:
            return _call_groq(system, messages, GROQ_MODEL_FAST, min(max_tokens, 4096))
        return f"⚠️ Groq error {r.status_code}: {err}"
    except requests.Timeout:
        if model != GROQ_MODEL_FAST:
            return _call_groq(system, messages, GROQ_MODEL_FAST, min(max_tokens, 4096))
        return "⚠️ Request timed out."
    except Exception as e:
        return f"⚠️ Connection error: {e}"


# ── Pexels ────────────────────────────────────────────────────
def _fetch_image(query: str):
    key = _get_pexels_key()
    if not key or not query:
        return None
    try:
        r = requests.get(
            "https://api.pexels.com/v1/search",
            params={"query": query, "per_page": 1, "orientation": "landscape"},
            headers={"Authorization": key},
            timeout=8,
        )
        photos = r.json().get("photos", [])
        if not photos:
            return None
        p = photos[0]
        return {
            "url": p["src"]["large"],
            "photographer": p.get("photographer", "Pexels"),
            "alt": p.get("alt", query),
            "pexels_url": p.get("url", "https://pexels.com"),
        }
    except Exception as e:
        print(f"Pexels error '{query}': {e}")
        return None

def get_images(query: str, count: int = 3) -> list:
    key = _get_pexels_key()
    if not key or not query:
        return []
    try:
        r = requests.get(
            "https://api.pexels.com/v1/search",
            params={"query": query, "per_page": count, "orientation": "landscape"},
            headers={"Authorization": key},
            timeout=8,
        )
        return [p["src"]["large"] for p in r.json().get("photos", [])]
    except Exception as e:
        print(f"Pexels error: {e}")
        return []


# ── YouTube via Invidious (REST API — no scraping) ────────────
def get_youtube_video_id(query: str):
    """
    Uses the Invidious public API instead of scraping YouTube HTML.
    Returns the first video ID, or None if unavailable.
    Falls back to a second Invidious instance if the primary is down.
    """
    if not query:
        return None

    instances = [
        "https://iv.ggtyler.dev/api/v1/search",
        "https://invidious.nerdvpn.de/api/v1/search",
    ]

    for url in instances:
        try:
            r = requests.get(
                url,
                params={"q": query, "type": "video", "fields": "videoId", "page": "1"},
                timeout=10,
            )
            if r.status_code == 200:
                results = r.json()
                if results and isinstance(results, list):
                    return results[0].get("videoId")
        except Exception as e:
            print(f"Invidious error ({url}): {e}")
            continue

    return None


# ── Slot parsers ──────────────────────────────────────────────
def _parse_images(text: str) -> list:
    """
    Handles both:
      IMAGE_SLOT: keyword phrase        ← new format (this file)
      IMAGE_SLOT_1: keyword phrase      ← old format (legacy)
    Returns list of query strings in order found.
    """
    results = re.findall(r"IMAGE_SLOT:\s*([^\n]+)", text)
    if not results:
        pairs = re.findall(r"IMAGE_SLOT_(\d+):\s*([^\n]+)", text)
        ordered = sorted(pairs, key=lambda x: int(x[0]))
        results = [q for _, q in ordered]
    return [q.strip() for q in results if q.strip()]

def _parse_video(text: str):
    """
    Handles both VIDEO_SLOT: and VIDEO_SLOT_1: formats.
    Returns the first query found.
    """
    m = re.search(r"VIDEO_SLOT(?:_\d+)?:\s*([^\n]+)", text)
    return m.group(1).strip() if m else None


# ── Public API ────────────────────────────────────────────────
def get_ai_response(
    user_message: str,
    blog_context: str = "",
    history: list = None,
) -> str:
    """
    Generate an AI response.

    `history` is a list of prior turns:
        [
            {"role": "user",      "content": "What is Docker?"},
            {"role": "assistant", "content": "Docker is ..."},
            ...
        ]
    Pass the last 6-8 turns to keep context without blowing the token limit.
    """
    history = history or []
    blog_mode = _is_blog(user_message)

    if blog_mode:
        user_msg = (
            f"{user_message}\n\n"
            "Write the COMPLETE article — minimum 2,000 words. "
            "7+ sections, 3-4 paragraphs each, PRO TIP in every section. "
            "IMAGE_SLOT at 2-3 breakpoints. VIDEO_SLOT once. Full FAQ with 5 Q&As. "
            "Use DROPCAP for the opening paragraph."
        )
        messages = history + [{"role": "user", "content": user_msg}]
        return _call_groq(_SYSTEM_BLOG, messages, GROQ_MODEL_MAIN, 8000)

    messages = history + [{"role": "user", "content": user_message}]
    return _call_groq(_SYSTEM_CHAT, messages, GROQ_MODEL_MAIN, 6000)


def process_query(
    user_message: str,
    blog_context: str = "",
    history: list = None,
) -> dict:
    """
    Full pipeline: LLM → parse slots → fetch images (parallel) + video.

    Returns:
        {
            "response":    str,        # raw LLM markdown
            "images":      list,       # [{url, photographer, alt, pexels_url}, ...]
            "video_id":    str | None, # YouTube video ID
            "video_query": str | None, # search query used
            "video_url":   str,        # direct watch or search fallback URL
        }
    """
    ai_text   = get_ai_response(user_message, blog_context, history)
    img_keys  = _parse_images(ai_text)
    vid_query = _parse_video(ai_text)
    video_id  = get_youtube_video_id(vid_query) if vid_query else None

    # Build a usable video URL regardless of whether we got an ID
    video_url = ""
    if vid_query:
        if video_id:
            video_url = f"https://www.youtube.com/watch?v={video_id}"
        else:
            video_url = (
                "https://www.youtube.com/results?search_query="
                + requests.utils.quote(vid_query)
            )

    # Fetch all Pexels images in parallel
    images = []
    if img_keys:
        with ThreadPoolExecutor(max_workers=min(len(img_keys), 4)) as pool:
            images = list(pool.map(_fetch_image, img_keys))

    return {
        "response":    ai_text,
        "images":      images,
        "video_id":    video_id,
        "video_query": vid_query,
        "video_url":   video_url,
    }


# ── Legacy compatibility ──────────────────────────────────────
def get_image(query: str) -> str:
    img = _fetch_image(query)
    return img["url"] if img else "/static/uploads/default.jpg"

def get_video(query: str) -> str:
    return (
        "https://www.youtube.com/results?search_query="
        + requests.utils.quote(query)
    )

def generate_article(topic: str) -> str:
    """Generate a full blog article for the given topic via LLM."""
    return get_ai_response(f"write a blog post about {topic}")


# ── Self-test ─────────────────────────────────────────────────
if __name__ == "__main__":
    print("Testing Invidious video lookup...")
    vid = get_youtube_video_id("python full course beginners 2024")
    if vid:
        print(f"✅ Got video ID: {vid}")
    else:
        print("❌ Could not get video ID (Invidious may be down)")

    print("\nTesting parallel image fetch...")
    imgs = get_images("artificial intelligence technology", 2)
    print(f"✅ Got {len(imgs)} images")

    print("\nTesting conversation history...")
    history = [
        {"role": "user",      "content": "What is Flask?"},
        {"role": "assistant", "content": "Flask is a lightweight Python web framework..."},
    ]
    reply = get_ai_response("How do I add authentication to it?", history=history)
    print(f"✅ Response length: {len(reply)} chars")

    print("\nAll tests done.")