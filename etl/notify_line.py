"""LINE 推播薦股 — 開盤前把當日 strong 薦股推到手機。

掛在 `scripts/run_morning_sync.sh` 尾端（chips / valuation / 月營收 T-1 都入庫後跑），
純讀 DB 復用 `api/services.py` 的 pick 函數，不重跑 ETL、不打 FinMind。

走 LINE **Messaging API 純推播**（LINE Notify 已於 2025-03-31 永久關閉，勿用）。
推播只需 Channel access token + 自己的 userId，不需 webhook / 對外 port：
  - `LINE_CHANNEL_TOKEN`：LINE Developers Console → Messaging API channel 的 long-lived token
  - `LINE_USER_ID`：同 channel Basic settings 的「Your user ID」（把 Bot 加好友後 push 即進聊天室）
兩者放 ~/.zshenv（比照 FINMIND_TOKEN）。

訊息預設用 **Flex 卡片**（carousel：一個模式一張卡，卡內每檔一列、整列可點進個股頁）；
`altText` / `--text` 走純文字版。Flex 沒有泡泡數限制問題（一模式一卡），純文字適合除錯。

CLI:
  python -m etl.notify_line                # Flex 卡片、strong-only、有就推、沒有就靜默
  python -m etl.notify_line --text         # 改用純文字版
  python -m etl.notify_line --dry-run      # 只印（Flex 印 JSON / text 印文字），不推
  python -m etl.notify_line --always       # 即使 0 檔也推（測通道用）
  python -m etl.notify_line --tag watch    # 放寬到 watch 以上（預設 strong）
  python -m etl.notify_line --top 5        # 每模式最多幾檔（預設 8，分數高者優先）
"""

from __future__ import annotations

import json
import os
import sys
from datetime import date
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from api import services

LINE_PUSH_URL = "https://api.line.me/v2/bot/message/push"
SITE = "https://twstock.tcoredata.com"

# tag 嚴格度排序：strong > watch > ref
_TAG_RANK = {"strong": 2, "watch": 1, "ref": 0}

# 推播的模式（順序 = 去重優先序：同一檔先歸前面的模式）。
# 每個 entry = (顯示名, 卡片主色, 取資料的 callable -> dict{"rows": [...], "snapshot_date": ...})
MODES: list[tuple[str, str, "callable"]] = [
    ("波段回檔", "#1F6FEB", lambda: services.weekly_picks(services.Thresholds(), limit=20, min_cap_yi=100)),
    ("核心成長", "#2EA043", lambda: services.weekly_growth_picks(services.Thresholds(), limit=15, min_cap_yi=500)),
]


def _salient_reasons(row: dict, n: int = 3) -> list[str]:
    """從 row['reasons']（dict[str, list[str]]，按維度分組）挑最醒目的幾條。
    優先 ✨ 標記（services 用它標亮點），再補其餘；去掉 ✨ 與前後空白。"""
    buckets = row.get("reasons") or {}
    flat: list[str] = []
    for lst in buckets.values():
        for s in lst or []:
            if s:
                flat.append(s)
    starred = [s for s in flat if "✨" in s]
    rest = [s for s in flat if "✨" not in s]
    picked = (starred + rest)[:n]
    return [s.replace("✨", "").strip() for s in picked]


def collect_sections(
    min_tag: str = "strong", top_per_mode: int = 8
) -> tuple[list[dict], str | None, int]:
    """跑各模式、過濾 tag、跨模式去重、每模式取前 N（rows 已按 tag tier + 分數排序）。
    回 (sections, snapshot_date, total)。
    section = {label, accent, picks:[{code, name, score, reasons}]}。單次 DB 讀，
    text / flex 兩種 render 共用。"""
    floor = _TAG_RANK.get(min_tag, 2)
    seen: set[str] = set()
    sections: list[dict] = []
    snapshot_date: str | None = None
    total = 0

    for label, accent, fetch in MODES:
        data = fetch()
        snapshot_date = snapshot_date or data.get("snapshot_date")
        picks: list[dict] = []
        for row in data.get("rows") or []:
            if len(picks) >= top_per_mode:
                break
            if _TAG_RANK.get(row.get("tag") or "ref", 0) < floor:
                continue
            code = row.get("code")
            if not code or code in seen:
                continue
            seen.add(code)
            picks.append(
                {
                    "code": code,
                    "name": row.get("name") or code,
                    "score": (row.get("scores") or {}).get("total"),
                    "reasons": _salient_reasons(row),
                }
            )
            total += 1
        if picks:
            sections.append({"label": label, "accent": accent, "picks": picks})

    return sections, snapshot_date, total


def _tag_label(min_tag: str) -> str:
    return {"strong": "strong", "watch": "watch 以上", "ref": "全部"}.get(min_tag, min_tag)


# ── 純文字版 ──────────────────────────────────────────────────────────


def build_text(sections: list[dict], snapshot_date: str | None, min_tag: str) -> str:
    header = f"📈 {date.today():%-m/%-d} 開盤前薦股（{_tag_label(min_tag)}）"
    if not sections:
        body = "（今日無符合條件的個股）"
    else:
        blocks = []
        for sec in sections:
            lines = []
            for p in sec["picks"]:
                score = f"{p['score']:g}" if p["score"] is not None else "-"
                lines.append(f"• {p['code']} {p['name']}  {score}分")
                if p["reasons"]:
                    lines.append(f"   {'・'.join(p['reasons'])}")
                lines.append(f"   {SITE}/stock/{p['code']}")
            blocks.append(f"【{sec['label']}】\n" + "\n".join(lines))
        body = "\n\n".join(blocks)
    footer = f"資料截至 {snapshot_date} 收盤" if snapshot_date else ""
    return f"{header}\n\n{body}" + (f"\n\n{footer}" if footer else "")


# ── Flex 卡片版 ──────────────────────────────────────────────────────


def _flex_row(pick: dict, accent: str) -> dict:
    """一檔 = 一個可點的 box（標題列 + 理由），整列 action 連到個股頁。"""
    score = f"{pick['score']:g}" if pick["score"] is not None else "-"
    contents: list[dict] = [
        {
            "type": "box",
            "layout": "horizontal",
            "contents": [
                {
                    "type": "text",
                    "text": f"{pick['code']} {pick['name']}",
                    "weight": "bold",
                    "size": "sm",
                    "color": "#111111",
                    "flex": 1,
                    "wrap": True,
                },
                {
                    "type": "text",
                    "text": f"{score}分",
                    "weight": "bold",
                    "size": "sm",
                    "color": accent,
                    "align": "end",
                    "flex": 0,
                },
            ],
        }
    ]
    reasons = pick["reasons"][:2]  # 卡片版精簡到 2 條，保持一列乾淨
    if reasons:
        contents.append(
            {
                "type": "text",
                "text": " · ".join(reasons),
                "size": "xxs",
                "color": "#888888",
                "wrap": True,
            }
        )
    return {
        "type": "box",
        "layout": "vertical",
        "spacing": "xs",
        "paddingAll": "sm",
        "action": {
            "type": "uri",
            "label": pick["code"],
            "uri": f"{SITE}/stock/{pick['code']}",
        },
        "contents": contents,
    }


def _flex_bubble(sec: dict) -> dict:
    body_contents: list[dict] = []
    for i, pick in enumerate(sec["picks"]):
        if i:
            body_contents.append({"type": "separator", "margin": "sm"})
        body_contents.append(_flex_row(pick, sec["accent"]))
    return {
        "type": "bubble",
        "size": "mega",
        "header": {
            "type": "box",
            "layout": "vertical",
            "backgroundColor": sec["accent"],
            "paddingAll": "md",
            "contents": [
                {
                    "type": "text",
                    "text": sec["label"],
                    "color": "#FFFFFF",
                    "weight": "bold",
                    "size": "lg",
                },
                {
                    "type": "text",
                    "text": f"strong · {len(sec['picks'])} 檔",
                    "color": "#EAF2FF",
                    "size": "xs",
                },
            ],
        },
        "body": {
            "type": "box",
            "layout": "vertical",
            "spacing": "sm",
            "contents": body_contents,
        },
    }


def build_flex(sections: list[dict], snapshot_date: str | None) -> dict | None:
    """回 Flex message 物件（含 altText）；無 picks 回 None。"""
    if not sections:
        return None
    bubbles = [_flex_bubble(sec) for sec in sections]
    summary = "、".join(f"{s['label']}{len(s['picks'])}" for s in sections)
    alt = f"📈 {date.today():%-m/%-d} 開盤前薦股 · {summary}"
    contents: dict
    if len(bubbles) == 1:
        contents = bubbles[0]
    else:
        contents = {"type": "carousel", "contents": bubbles}
    # snapshot footer 塞進每張卡 body 末尾
    if snapshot_date:
        for b in bubbles:
            b["body"]["contents"].append({"type": "separator", "margin": "md"})
            b["body"]["contents"].append(
                {
                    "type": "text",
                    "text": f"資料截至 {snapshot_date} 收盤",
                    "size": "xxs",
                    "color": "#AAAAAA",
                    "margin": "sm",
                }
            )
    return {"type": "flex", "altText": alt[:400], "contents": contents}


# ── 推播 ──────────────────────────────────────────────────────────────


def push_messages(token: str, user_id: str, messages: list[dict]) -> None:
    body = json.dumps({"to": user_id, "messages": messages}).encode("utf-8")
    req = Request(
        LINE_PUSH_URL,
        data=body,
        method="POST",
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        },
    )
    with urlopen(req, timeout=20) as resp:
        print(f"✓ LINE 推播成功（HTTP {resp.status}）")


def main(argv: list[str]) -> int:
    dry_run = "--dry-run" in argv
    always = "--always" in argv
    use_text = "--text" in argv
    min_tag = "strong"
    if "--tag" in argv:
        i = argv.index("--tag")
        if i + 1 < len(argv):
            min_tag = argv[i + 1]
    top_per_mode = 8
    if "--top" in argv:
        i = argv.index("--top")
        if i + 1 < len(argv):
            top_per_mode = int(argv[i + 1])

    sections, snapshot_date, count = collect_sections(min_tag=min_tag, top_per_mode=top_per_mode)

    if count == 0 and not always:
        print(f"無符合 {min_tag} 條件的薦股，今日不推播")
        return 0

    # 組訊息：Flex（預設）或純文字。Flex 無 picks（--always 0 檔）退回純文字。
    text = build_text(sections, snapshot_date, min_tag)
    if use_text:
        message = {"type": "text", "text": text}
    else:
        flex = build_flex(sections, snapshot_date)
        message = flex if flex is not None else {"type": "text", "text": text}

    if dry_run:
        print("─── DRY RUN（不推播）───")
        if message["type"] == "flex":
            print(json.dumps(message, ensure_ascii=False, indent=2))
        else:
            print(message["text"])
        return 0

    token = os.environ.get("LINE_CHANNEL_TOKEN")
    user_id = os.environ.get("LINE_USER_ID")
    if not token or not user_id:
        # 尚未設定憑證 → 安靜跳過（return 0），避免每天 morning sync 印 FAILED 假警報。
        # 「有設但 API 失敗」才回非 0、讓 run_step 標 FAILED。
        print("ⓘ 未設定 LINE_CHANNEL_TOKEN / LINE_USER_ID（放 ~/.zshenv），跳過推播")
        return 0

    try:
        push_messages(token, user_id, [message])
    except HTTPError as e:
        detail = e.read().decode("utf-8", "replace")
        print(f"✗ LINE API 回 HTTP {e.code}：{detail}", file=sys.stderr)
        return 1
    except URLError as e:
        print(f"✗ 連 LINE API 失敗：{e.reason}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
