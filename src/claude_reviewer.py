"""
Claude による校閲（ローカル LLM が書いた原稿を、公開前に直す）。

5つのリポジトリ（neo-sf-aozora / solve-school-problems / rikejo-science-novel /
cybersecurity-novel / pc-4os-guide）で同じファイルを使う。作品ごとの違いは PROFILES に書く。

- 筋・結末・文体・構成は変えず、誤りだけを直す。
- 冒頭（front matter と、その直後の引用ブロックや「原案」の行）と参考文献の節は
  Claude に渡すが書き換えさせない。返ってきた本文だけを差し替える。
- 校閲できなかった・不合格だった原稿は公開に回さない（review_or_hold が pending_review/ に置く）。

費用がかかるので、ふだんは無効。CLAUDE_REVIEW=1 を付けたときだけ校閲する。
  例（PowerShell）: $env:CLAUDE_REVIEW = "1"; python -u -m src.batch_stock -n 1

API キーは、環境変数 → リポジトリの .env → 1つ上のフォルダの .env の順に探す。
（C:\\ClaudeCode\\src\\pipeline\\.env に1つ置けば5つとも使える。どれも git の対象外）

単体で試す:
    python -m src.claude_reviewer 原稿.md --profile neo-sf --out 校閲後.md --report 記録.json
"""
import argparse
import json
import logging
import os
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional

logger = logging.getLogger("claude-reviewer")

REVIEW_MODEL = os.getenv("CLAUDE_REVIEW_MODEL", "claude-opus-5-5")
REVIEW_EFFORT = os.getenv("CLAUDE_REVIEW_EFFORT", "high")

REPO_ROOT = Path(__file__).resolve().parent.parent

# ---------------------------------------------------------------------------
# 作品ごとの設定
# ---------------------------------------------------------------------------
PROFILES: Dict[str, dict] = {
    "neo-sf": {
        "genre": (
            "青空文庫の古典を原案にして、現代科学で語り直したSF短編です。"
            "本文のあとに「作中技術のやさしい解説」が付いています。"
        ),
        "refs": r"^#{0,6}\s*【引用・参考文献",
        "rules": [
            "原作（青空文庫の作品）について、確かでない事実（あらすじ・登場人物・刊行年など）を書き足さない。",
            "解説の「現実の科学」の項は、参考文献と広く知られた事実の範囲にとどめる。",
        ],
    },
    "solve-school": {
        "genre": (
            "学校管理職・教育委員会向けに、学校の課題を教育法規で解決していく短編小説です。"
            "本文のあとに「作中法規・教育法制のやさしい解説」が付いています。読者は現職の教員です。"
        ),
        "refs": r"^#{0,6}\s*【引用・参考文献",
        "rules": [
            "法令名・条番号・条文の内容が正しいかを特に確かめる。法律に無い罰則・義務・効力を書いていたら、法律どおりに直す"
            "（例: 罰則の無い義務に「行政罰を問われる」と書かない）。確かでない条番号は条番号を外して一般的な書き方にする。",
            "法令の略称は一般に使われるもの（例:「児童虐待防止法」）にそろえる。",
            "文部科学省の通知や答申の内容を、確かでないまま断定しない。",
        ],
    },
    "rikejo": {
        "genre": (
            "高校生の女子が大学の研究室を訪れて最先端の科学に触れる、ライトノベル調の連作短編です。"
            "本文のあとに「理系女子のためのやさしい最新科学コラム＆大学研究室ガイド」が付いています。読者は高校生です。"
        ),
        "refs": r"^#{0,6}\s*\S*\s*【引用・参考文献",
        "rules": [
            "科学の説明の誤りを直す（例: 量子もつれで情報が瞬時に伝わる、という説明は誤り）。高校生向けのやさしさは保つ。",
            "物語の冒頭の引用ブロック（舞台・テーマ・登場人物）と本文の人物設定（名前・学年・話し方）を合わせる。",
            "大学・学部・入試・教員免許の制度について、確かでないことを断定しない。",
        ],
    },
    "cybersecurity": {
        "genre": (
            "高校の情報科学部と大学のメンターがサイバー事案を解決する、青春ライトノベルの連作です。"
            "冒頭に4コマ漫画のセリフ表（日本語と英語）、次に小説本文、最後に高校生向けの深掘りコラムがあります。読者は高校生です。"
        ),
        "refs": None,
        "rules": [
            "登場人物の設定（城崎悠真＝横浜国大1年・SPIRAL学生研究員、橘葵＝高校3年、神崎蓮＝高校1年、白石結衣＝高校1年）"
            "はシリーズの決まりなので変えない。本文がこの設定と食い違っていたら（例:「大学院一年生」）設定に合わせる。",
            "中国語の漢字や中国語の語（例:「存储」「决定边界」）は日本語に直す。",
            "4コマのセリフ表は、表の形（行と列の数、| の区切り）を保つ。中身が「…」だけのセリフは、場面に合う短いセリフを補ってよい。"
            "英語の列は日本語のセリフと意味を合わせる。",
            "セキュリティ技術の説明の誤りを直す。実在しない攻撃名・技術名を実在するように書かない。",
            "攻撃の具体的な手順（そのまま悪用できるコマンドなど）は書き足さない。",
        ],
    },
    "pc-4os": {
        "genre": (
            "Windows 11・macOS・iOS・Android の4つの OS で同じ作業をする手順を比べる解説記事です。読者は一般の利用者です。"
        ),
        "refs": r"^#{1,6}\s*参考文献",
        "rules": [
            "存在しないメニュー名・ボタン名・設定項目・機能、OS の取り違え（例: Windows 10 の画面を 11 として書く、"
            "その OS に無い機能を書く）、エディションの誤り（例: Pro 限定でない機能を Pro 限定と書く）を直す。",
            "メニューの正確な名前や場所に確信が持てないときは、新しい名前を作らず、確かな範囲の一般的な書き方に直す"
            "（例:「設定アプリで○○を検索する」）。直した箇所は issues に入れる。",
            "誤りが多く、記事の半分以上を直さないと正しくならないときは verdict を reject にする。",
        ],
    },
}

# ---------------------------------------------------------------------------

SYSTEM_TEMPLATE = """あなたは日本語の原稿の校閲者です。ローカルの小さな言語モデルが書いた原稿を、公開前に校閲します。

# 原稿の種類
{genre}

# 守ること
- 書き直しではなく校閲です。筋・結末・登場人物・場面の順序・語り口・記事の構成は変えません。
- 直す箇所は必要最小限にします。文章の好みで言い換えません。
- 見出し（# で始まる行や【】の見出し）の行数と順番、表の行数は変えません。
- 確かでない事実を新しく書き足しません。

# 直すもの
1. 誤字・脱字、文字化けや外国語の混じった崩れた語、意味の通らない文。
2. 視点・人称・人物名の取り違え、人物設定の食い違い。
3. 同じ文・同じ段落・同じ台詞の繰り返し。重複した方を削ります。
4. 実在の大学・研究所・企業・人物が、架空の研究や出来事の当事者として書かれている箇所。
   架空の名前か一般的な言い方（「ある大学の研究室」など）に置き換えます。
5. 解説・コラムの事実の誤り、根拠の無い数値、誇張（「最新の研究で〜が可能になった」など）。確かな範囲まで弱めます。
   参考文献が付いている場合は、それと食い違う説明や、参考文献に無い研究を「実在する」とする書き方を直します。
6. 本文と解説の食い違い（本文に無い技術を解説が説明している など）。解説の側を本文に合わせます。

# この原稿に特有の注意
{rules}

# 不合格（verdict = "reject"）にするとき
校閲で直しきれないときだけです。例: 本文が途中で切れている、大半が崩れていて読めない、
題材とまったく関係が無い、人を傷つける表現が中心にある。

# 出力
- revised_text には、渡された【校閲する部分】を校閲した全文を、Markdown の書式を保って入れます。
  冒頭と参考文献の節は含めません。
- issues には、直した箇所を1件ずつ入れます（original と fix は該当箇所の短い抜き出し）。
- 直す必要が無ければ verdict = "ok" とし、revised_text には元の文をそのまま入れます。
"""

OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "verdict": {"type": "string", "enum": ["ok", "revised", "reject"]},
        "summary": {"type": "string"},
        "issues": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "category": {
                        "type": "string",
                        "enum": [
                            "typo", "garbled", "pov", "repetition", "real_institution",
                            "fact", "law", "consistency", "structure", "other",
                        ],
                    },
                    "original": {"type": "string"},
                    "fix": {"type": "string"},
                    "reason": {"type": "string"},
                },
                "required": ["category", "original", "fix", "reason"],
                "additionalProperties": False,
            },
        },
        "revised_text": {"type": "string"},
    },
    "required": ["verdict", "summary", "issues", "revised_text"],
    "additionalProperties": False,
}


class ReviewFailed(Exception):
    """校閲ができなかった、または不合格だった。原稿は公開に回さない。"""

    def __init__(self, message: str, report: Optional[dict] = None):
        super().__init__(message)
        self.report = report or {}


@dataclass
class ReviewResult:
    markdown: str
    verdict: str
    summary: str
    issues: List[dict] = field(default_factory=list)
    model: str = ""
    usage: dict = field(default_factory=dict)

    def to_report(self) -> dict:
        return {
            "verdict": self.verdict,
            "summary": self.summary,
            "issues": self.issues,
            "model": self.model,
            "usage": self.usage,
        }


# ---------------------------------------------------------------------------
# API キー
# ---------------------------------------------------------------------------
def _load_env_files():
    for p in (REPO_ROOT / ".env", REPO_ROOT.parent / ".env"):
        if not p.exists():
            continue
        for line in p.read_text(encoding="utf-8-sig", errors="ignore").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            k, v = k.strip(), v.strip().strip('"').strip("'")
            if k and v and not os.environ.get(k):
                os.environ[k] = v


def review_enabled() -> bool:
    """
    校閲は費用がかかる（1本あたり約0.1〜0.35ドル）ので、ふだんは使わない。
    環境変数 CLAUDE_REVIEW=1 を付けて実行したときだけ動く（2026-12-04 ユーザー判断）。
    """
    _load_env_files()
    return os.getenv("CLAUDE_REVIEW", "").strip().lower() in ("1", "true", "yes", "on")


def has_api_key() -> bool:
    _load_env_files()
    return bool(os.getenv("ANTHROPIC_API_KEY") or os.getenv("ANTHROPIC_AUTH_TOKEN"))


def require_api_key():
    """生成を始める前に呼ぶ。校閲が有効なのにキーが無ければ止める（何時間も生成してから失敗しないように）。"""
    if not review_enabled():
        logger.info("Claude 校閲は無効（使うときは CLAUDE_REVIEW=1 を付けて実行する）。")
        return
    if not has_api_key():
        logger.error(
            "ANTHROPIC_API_KEY が無いので Claude 校閲ができない。"
            f"{REPO_ROOT / '.env'} か {REPO_ROOT.parent / '.env'} に書いてから実行する。"
        )
        sys.exit(1)


# ---------------------------------------------------------------------------
# 原稿の分割と検査
# ---------------------------------------------------------------------------
def split_story(markdown: str, profile: str):
    """(冒頭, 校閲する部分, 参考文献の節) に分ける。"""
    prof = PROFILES[profile]
    lines = markdown.splitlines(keepends=True)
    first = lines[0].strip() if lines else ""
    if first == "---":
        close = lambda s: s == "---"  # noqa: E731
    elif first == "<!--":  # pc-4os-guide は HTML コメントにメタ情報を書く
        close = lambda s: s == "-->"  # noqa: E731
    else:
        raise ReviewFailed("front matter が無い（原稿の形式が想定と違う）")
    end = next((i for i in range(1, len(lines)) if close(lines[i].strip())), None)
    if end is None:
        raise ReviewFailed("front matter が閉じていない")
    head_end = end + 1
    # front matter の直後の空行・引用ブロック・「原案」の行も冒頭に含める
    while head_end < len(lines):
        s = lines[head_end].strip()
        if s == "" or s.startswith(">") or "原案" in s:
            head_end += 1
        else:
            break
    head = "".join(lines[:head_end])
    rest = "".join(lines[head_end:])

    refs = ""
    if prof["refs"]:
        m = re.search(prof["refs"], rest, flags=re.MULTILINE)
        if not m:
            raise ReviewFailed("参考文献の節が見つからない（原稿の形式が想定と違う）")
        middle, refs = rest[: m.start()], rest[m.start():]
        # 参考文献の直前の区切り線は参考文献側に残す
        sep = re.search(r"\n-{3,}\s*\n\s*$", middle)
        if sep:
            refs = middle[sep.start():].lstrip("\n") + refs
            middle = middle[: sep.start()] + "\n"
    else:
        middle = rest
    if not middle.strip():
        raise ReviewFailed("本文が空")
    return head, middle, refs


def _structure(text: str):
    lines = text.splitlines()
    return {
        "見出し": sum(1 for l in lines if re.match(r"^\s*#{1,6}\s", l) or re.match(r"^\s*【[^】]+】\s*$", l)),
        "表の行": sum(1 for l in lines if l.lstrip().startswith("|")),
    }


def _check_front_matter(head: str):
    m = re.search(r'^title:\s*"?(.*?)"?\s*$', head, flags=re.MULTILINE)
    if m is not None:
        title = re.sub(r"^第\s*\d+\s*話", "", m.group(1)).strip()
        if not title:
            raise ReviewFailed("front matter の題名が空（生成の不具合）")


def _check_revised(original: str, revised: str):
    if not revised.strip():
        raise ReviewFailed("校閲結果の本文が空")
    ratio = len(revised) / max(len(original), 1)
    if not 0.6 <= ratio <= 1.3:
        raise ReviewFailed(f"校閲結果の長さが元の {ratio:.0%}（筋を変えた可能性がある）")
    if "（了）" in original and "（了）" not in revised:
        raise ReviewFailed("校閲結果に「（了）」が無い（本文が途中で切れた可能性がある）")
    a, b = _structure(original), _structure(revised)
    if a != b:
        raise ReviewFailed(f"校閲で構成が変わった（元 {a} → 校閲後 {b}）")


# ---------------------------------------------------------------------------
# 校閲
# ---------------------------------------------------------------------------
def _work_label(work: Optional[dict]) -> str:
    if not work:
        return "（題材の情報なし）"
    keep = ("title", "author", "aozora_url", "problem_title", "category", "theme", "os", "topic")
    parts = [f"{k}: {work[k]}" for k in keep if work.get(k)]
    return "題材: " + " / ".join(parts) if parts else "（題材の情報なし）"


def review_story(markdown: str, work: Optional[dict] = None, profile: str = "neo-sf") -> ReviewResult:
    """原稿を校閲して ReviewResult を返す。できなければ ReviewFailed。"""
    if profile not in PROFILES:
        raise ReviewFailed(f"未知のプロファイル: {profile}")
    try:
        import anthropic
    except ImportError as e:
        raise ReviewFailed("anthropic パッケージが入っていない（pip install anthropic）") from e
    if not has_api_key():
        raise ReviewFailed("ANTHROPIC_API_KEY が無い（.env に書く）")

    head, middle, refs = split_story(markdown, profile)
    _check_front_matter(head)

    prof = PROFILES[profile]
    system = SYSTEM_TEMPLATE.format(
        genre=prof["genre"],
        rules="\n".join(f"- {r}" for r in prof["rules"]),
    )
    user_text = (
        f"{_work_label(work)}\n\n"
        "【冒頭（参考。書き換えない）】\n"
        f"{head}\n"
        + (f"【参考文献（参考。書き換えない。解説の照合に使う）】\n{refs}\n" if refs else "")
        + "【校閲する部分】\n"
        f"{middle}"
    )

    client = anthropic.Anthropic()
    try:
        with client.beta.messages.stream(
            model=REVIEW_MODEL,
            max_tokens=48000,
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
            thinking={"type": "adaptive"},
            output_config={
                "effort": REVIEW_EFFORT,
                "format": {"type": "json_schema", "schema": OUTPUT_SCHEMA},
            },
            system=system,
            messages=[{"role": "user", "content": user_text}],
        ) as stream:
            message = stream.get_final_message()
    except anthropic.APIStatusError as e:
        raise ReviewFailed(f"Claude API エラー {e.status_code}: {e.message}") from e
    except anthropic.APIConnectionError as e:
        raise ReviewFailed(f"Claude API に接続できない: {e}") from e

    usage = {
        "input_tokens": getattr(message.usage, "input_tokens", None),
        "output_tokens": getattr(message.usage, "output_tokens", None),
    }
    if message.stop_reason == "refusal":
        raise ReviewFailed("Claude が校閲を断った（refusal）", {"usage": usage})
    if message.stop_reason == "max_tokens":
        raise ReviewFailed("校閲結果が途中で切れた（max_tokens）", {"usage": usage})

    text = next((b.text for b in message.content if b.type == "text"), "")
    try:
        data = json.loads(text)
    except json.JSONDecodeError as e:
        raise ReviewFailed(f"校閲結果を JSON として読めない: {e}", {"usage": usage}) from e

    report = {
        "verdict": data.get("verdict"),
        "summary": data.get("summary"),
        "issues": data.get("issues", []),
        "model": message.model,
        "usage": usage,
    }
    if data.get("verdict") == "reject":
        raise ReviewFailed(f"校閲で不合格: {data.get('summary')}", report)

    revised_middle = data.get("revised_text", "")
    try:
        _check_revised(middle, revised_middle)
    except ReviewFailed as e:
        raise ReviewFailed(str(e), report) from e
    if not revised_middle.endswith("\n"):
        revised_middle += "\n"
    if not revised_middle.startswith("\n") and not head.endswith("\n\n"):
        revised_middle = "\n" + revised_middle
    revised = head + revised_middle + (("\n" + refs) if refs else "")

    return ReviewResult(
        markdown=revised,
        verdict=data.get("verdict", ""),
        summary=data.get("summary", ""),
        issues=data.get("issues", []),
        model=message.model,
        usage=usage,
    )


def review_or_hold(markdown: str, stem: str, profile: str, work: Optional[dict] = None,
                   work_id: Optional[str] = None) -> Optional[str]:
    """
    生成の流れから呼ぶ。校閲に通れば校閲後の Markdown を返し、記録を data/reviews/<stem>.json に書く。
    通らなければ原稿を pending_review/<stem>.md に置いて None を返す（呼び出し側は公開に回さない）。
    その前に必ず draft_quality で崩れ（中国語の字・英字の切れ端・繰り返し・題名が空・途中で切れた）を
    検査し、直せるものはローカル LLM で直す（費用なし）。直せなければ保留にする。
    Claude 校閲が無効（CLAUDE_REVIEW が未設定）のときは、崩れの検査と修正だけをして返す。
    """
    from src.draft_quality import repair

    def _hold(reason: str, report: dict, text: str) -> None:
        pending = REPO_ROOT / "pending_review" / f"{stem}.md"
        pending.parent.mkdir(parents=True, exist_ok=True)
        pending.write_text(text, encoding="utf-8")
        pending.with_suffix(".review.json").write_text(
            json.dumps({"error": reason, **report}, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        logger.error(f"公開に回さない: {reason} -> {pending}")

    markdown, q = repair(markdown, profile)
    if q.issues or q.fixed:
        logger.info(f"崩れの検査: 見つかった {len(q.issues)} / 直した {len(q.fixed)} / 残った {len(q.remaining)} / 直せない {len(q.fatal)}")
    if not q.ok:
        _hold("崩れが残った: " + " / ".join(q.fatal + q.remaining), {"quality": q.to_dict()}, markdown)
        return None
    if q.fixed:
        qpath = REPO_ROOT / "data" / "reviews" / f"{stem}.quality.json"
        qpath.parent.mkdir(parents=True, exist_ok=True)
        qpath.write_text(json.dumps({"work_id": work_id, **q.to_dict()}, ensure_ascii=False, indent=2), encoding="utf-8")

    if not review_enabled():
        return markdown
    logger.info(f"Claude で校閲中: {stem}")
    try:
        result = review_story(markdown, work, profile)
    except ReviewFailed as e:
        _hold(f"Claude 校閲に通らなかった: {e}", e.report, markdown)
        return None
    report_path = REPO_ROOT / "data" / "reviews" / f"{stem}.json"
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(
        json.dumps({"work_id": work_id, **result.to_report()}, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    logger.info(f"校閲済み: {result.verdict}・修正 {len(result.issues)} 件 -> {report_path}")
    return result.markdown


def main():
    logging.basicConfig(level=logging.INFO, format="[%(levelname)s] %(message)s")
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    p = argparse.ArgumentParser(description="ローカル LLM の原稿を Claude で校閲する")
    p.add_argument("path", help="原稿の Markdown")
    p.add_argument("--profile", required=True, choices=sorted(PROFILES))
    p.add_argument("--out", help="校閲後の Markdown の保存先（省略時は表示だけ）")
    p.add_argument("--report", help="校閲の記録（JSON）の保存先")
    args = p.parse_args()

    src_text = Path(args.path).read_text(encoding="utf-8")
    try:
        result = review_story(src_text, profile=args.profile)
    except ReviewFailed as e:
        print(f"校閲できなかった: {e}")
        if args.report:
            Path(args.report).write_text(
                json.dumps({"error": str(e), **e.report}, ensure_ascii=False, indent=2), encoding="utf-8"
            )
        sys.exit(2)

    if args.out:
        Path(args.out).write_text(result.markdown, encoding="utf-8")
    if args.report:
        Path(args.report).write_text(json.dumps(result.to_report(), ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"判定: {result.verdict} / 修正 {len(result.issues)} 件 / {result.model} / {result.usage}")
    print(result.summary)
    for it in result.issues:
        print(f"- [{it['category']}] {it['original']} → {it['fix']}（{it['reason']}）")


if __name__ == "__main__":
    main()
