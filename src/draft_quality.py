"""
ローカル LLM の原稿の「崩れ」を機械で見つけ、直せるものはローカル LLM（費用なし）で直す。

5つのリポジトリで同じファイルを使う。claude_reviewer.review_or_hold から毎回呼ばれる
（Claude 校閲が無効でも、こちらは必ず動く）。

見つけるもの:
- 中国語の字・見慣れない字（cp932 で表せない漢字。例: 这 显 储 两 傪）、ハングル
- 英字の切れ端の混入（例:「マヨランナフェイrmionic」「ダarcy」「学department」）
- 同じ段落の繰り返し
- 題名が空（「第N話 」だけ など）
- 必ずあるはずの見出しや「（了）」が無い（途中で切れた）

直し方:
- 同じ段落の繰り返し → 後の方を消す（機械的に）
- 中国語の字・英字の切れ端 → その段落だけを rtx5060lp の shosetsu に直させる。直らなければ元のまま
- 題名が空・見出しが無い → 直せないので「保留」（呼び出し側は公開に回さない）

単体で試す（LLM を呼ばずに検査だけ）:
    python -m src.draft_quality 原稿.md --profile rikejo
直すところまで試す:
    python -m src.draft_quality 原稿.md --profile rikejo --fix --out 直した原稿.md
"""
import argparse
import json
import logging
import os
import re
import sys
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional, Tuple

logger = logging.getLogger("draft-quality")

FIX_HOST = os.getenv("DRAFT_FIX_HOST", "http://192.168.128.62:11434")  # rtx5060lp
FIX_MODEL = os.getenv("DRAFT_FIX_MODEL", "shosetsu:latest")
FIX_TIMEOUT = 300
MAX_FIX_PARAGRAPHS = 20

# 作品ごとに「必ずあるはずのもの」。無ければ途中で切れたとみなす。
REQUIRED = {
    "neo-sf": ["（了）", "【作中技術", "【引用・参考文献"],
    "rikejo": ["（了）", "【理系女子", "【引用・参考文献"],
    "cybersecurity": ["## 💬", "## 📖", "## 💡"],
    "solve-school": ["【引用・参考文献"],
    "pc-4os": ["## まとめ", "## 参考文献"],
}

UNITS = {
    "bps", "kbps", "mbps", "gbps", "fps", "dpi", "ppi", "mah", "khz", "mhz", "ghz",
    "kwh", "mwh", "gwh", "kbyte", "mbyte", "gbyte",
}
CJK = re.compile(r"[一-鿿㐀-䶿]")
HANGUL = re.compile(r"[가-힯ᄀ-ᇿ]")
GARBLE_KATA = re.compile(r"[ァ-ヺ]([a-z]{3,})")
GARBLE_KANJI = re.compile(r"[一-鿿]([a-z]{5,})")


@dataclass
class QualityReport:
    issues: List[str] = field(default_factory=list)      # 見つかったもの（直す前）
    fixed: List[str] = field(default_factory=list)       # 直したもの
    remaining: List[str] = field(default_factory=list)   # 直せなかったもの
    fatal: List[str] = field(default_factory=list)       # 直せない種類（保留にする理由）

    @property
    def ok(self) -> bool:
        return not self.remaining and not self.fatal

    def to_dict(self) -> dict:
        return {"issues": self.issues, "fixed": self.fixed, "remaining": self.remaining, "fatal": self.fatal}


# ---------------------------------------------------------------------------
# 検査
# ---------------------------------------------------------------------------
def _not_cp932(ch: str) -> bool:
    try:
        ch.encode("cp932")
        return False
    except UnicodeEncodeError:
        return True


def _strip_non_prose(line: str) -> str:
    line = re.sub(r"`[^`]*`", "", line)
    line = re.sub(r"\[[^\]]*\]\([^)]*\)", "", line)
    line = re.sub(r"https?://\S+", "", line)
    return line


def paragraph_problems(par: str) -> List[str]:
    """段落の中の崩れ（LLM に直させる種類）を返す。"""
    probs = []
    text = "\n".join(_strip_non_prose(l) for l in par.splitlines())
    odd = sorted({c for c in CJK.findall(text) if _not_cp932(c)})
    if odd:
        probs.append("中国語の字・見慣れない字: " + "".join(odd))
    if HANGUL.search(text):
        probs.append("ハングルの混入")
    garb = [m.group(0) for m in GARBLE_KATA.finditer(text) if m.group(1) not in UNITS]
    garb += [m.group(0) for m in GARBLE_KANJI.finditer(text) if m.group(1) not in UNITS]
    if garb:
        probs.append("英字の切れ端の混入: " + "、".join(sorted(set(garb))))
    return probs


def _split_paragraphs(markdown: str) -> List[str]:
    """空行で段落に分ける（コードブロックは1つの段落として扱う）。"""
    parts, buf, fence = [], [], False
    for line in markdown.split("\n"):
        if line.strip().startswith("```"):
            fence = not fence
        if not fence and line.strip() == "" and buf:
            parts.append("\n".join(buf))
            buf = []
            parts.append(line)  # 区切りの行（空白だけの行も）は元のまま残す
            continue
        buf.append(line)
    if buf:
        parts.append("\n".join(buf))
    return parts


def _is_front_matter_or_code(par: str) -> bool:
    s = par.lstrip()
    return s.startswith("---") or s.startswith("<!--") or s.startswith("```")


def _title_problem(markdown: str) -> Optional[str]:
    m = re.search(r'^title:\s*"?(.*?)"?\s*$', markdown, flags=re.MULTILINE)
    if m is None:
        return None
    if not re.sub(r"^第\s*\d+\s*話", "", m.group(1)).strip():
        return "題名が空"
    return None


def check(markdown: str, profile: str) -> Tuple[List[str], List[str]]:
    """(LLM で直せる崩れ, 直せない崩れ) を返す。"""
    fixable, fatal = [], []
    for par in _split_paragraphs(markdown):
        if not par.strip() or _is_front_matter_or_code(par):
            continue
        for p in paragraph_problems(par):
            fixable.append(f"{p}（{par.strip()[:30]}…）")
    if _duplicate_paragraphs(markdown):
        fixable.append("同じ段落の繰り返し")
    t = _title_problem(markdown)
    if t:
        fatal.append(t)
    for mk in REQUIRED.get(profile, []):
        if mk not in markdown:
            fatal.append(f"「{mk}」が無い（途中で切れた可能性）")
    return fixable, fatal


def _norm(par: str) -> str:
    return re.sub(r"\s+", "", par)


def _duplicate_paragraphs(markdown: str) -> List[str]:
    seen, dups = set(), []
    for par in _split_paragraphs(markdown):
        n = _norm(par)
        if len(n) < 40 or n.startswith("|") or n.startswith("#"):
            continue
        if n in seen:
            dups.append(par)
        seen.add(n)
    return dups


# ---------------------------------------------------------------------------
# 修正
# ---------------------------------------------------------------------------
def _remove_duplicates(markdown: str) -> Tuple[str, int]:
    seen, out, removed = set(), [], 0
    parts = _split_paragraphs(markdown)
    for par in parts:
        n = _norm(par)
        if len(n) >= 40 and not n.startswith("|") and not n.startswith("#"):
            if n in seen:
                removed += 1
                continue
            seen.add(n)
        out.append(par)
    if not removed:
        return markdown, 0
    text = "\n".join(out)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text, removed


FIX_SYSTEM = (
    "あなたは日本語の文章の校正者です。渡された段落の崩れだけを直し、直した段落だけを出力します。"
    "説明、前置き、引用符、見出しの追加はしません。意味・内容・語り口・Markdown の記号（**、>、-、| など）は変えません。"
)


def _ollama_fix(par: str, problems: List[str]) -> Optional[str]:
    prompt = (
        "次の段落には崩れがあります。\n"
        + "\n".join(f"- {p}" for p in problems)
        + "\n\n直し方:\n"
        "- 中国語の字は、同じ意味の日本語の言い方にする（例: 这→この、显示→表示、储存→保存）。\n"
        "- 英字の切れ端は、前後から意図した語を考えて正しい日本語かカタカナ語にする（例: カurve→カーブ、学department→学部）。\n"
        "- それ以外は一字も変えない。\n\n"
        "【段落】\n" + par
    )
    body = {
        "model": FIX_MODEL,
        "stream": False,
        "think": False,  # 考える段階に出力枠を使い切って本文が空になることがあった
        "messages": [{"role": "system", "content": FIX_SYSTEM}, {"role": "user", "content": prompt}],
        "options": {"temperature": 0.2, "num_ctx": 8192, "num_predict": max(1024, len(par) * 3)},
    }
    try:
        req = urllib.request.Request(
            FIX_HOST.rstrip("/") + "/api/chat",
            data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=FIX_TIMEOUT) as r:
            data = json.loads(r.read().decode("utf-8"))
    except Exception as e:
        logger.warning(f"ローカル LLM（{FIX_HOST} {FIX_MODEL}）に直させられない: {e}")
        return None
    out = (data.get("message") or {}).get("content", "")
    out = re.sub(r"<think>.*?</think>", "", out, flags=re.DOTALL).strip()
    out = re.sub(r"^(【?(修正後|段落|直した段落)】?[:：]?\s*)", "", out).strip()
    if out.startswith("```"):
        out = re.sub(r"^```\w*\n?|\n?```$", "", out).strip()
    if not out:
        logger.warning(f"ローカル LLM の返事が空（done_reason={data.get('done_reason')}）")
    return out or None


def _acceptable(original: str, fixed: str) -> bool:
    if not fixed:
        return False
    ratio = len(fixed) / max(len(original), 1)
    if not 0.6 <= ratio <= 1.5:
        return False
    if paragraph_problems(fixed):
        return False
    # Markdown の行頭記号（見出し・引用・表・箇条書き）の数を変えていないか
    def marks(s):
        return [l.lstrip()[:1] for l in s.splitlines() if l.strip() and l.lstrip()[:1] in "#>|-*"]
    return marks(original) == marks(fixed)


def repair(markdown: str, profile: str, use_llm: bool = True) -> Tuple[str, QualityReport]:
    """崩れを直した原稿と報告を返す。report.ok が False なら保留にすること。"""
    rep = QualityReport()
    fixable, fatal = check(markdown, profile)
    rep.issues = fixable + fatal
    rep.fatal = list(fatal)

    text, removed = _remove_duplicates(markdown)
    if removed:
        rep.fixed.append(f"同じ段落の繰り返しを {removed} 個消した")

    parts = _split_paragraphs(text)
    tried = 0
    for i, par in enumerate(parts):
        if not par.strip() or _is_front_matter_or_code(par):
            continue
        probs = paragraph_problems(par)
        if not probs:
            continue
        if not use_llm or tried >= MAX_FIX_PARAGRAPHS:
            rep.remaining.append(f"{'; '.join(probs)}（{par.strip()[:30]}…）")
            continue
        tried += 1
        fixed = None
        for _ in range(2):  # 1回で直らなければもう1回だけ
            cand = _ollama_fix(par, probs)
            if cand and _acceptable(par, cand):
                fixed = cand
                break
        if fixed:
            parts[i] = fixed
            rep.fixed.append(f"{'; '.join(probs)} → 直した（{fixed.strip()[:30]}…）")
        else:
            rep.remaining.append(f"{'; '.join(probs)}（{par.strip()[:30]}…）")
    text = "\n".join(parts)
    return text, rep


def main():
    logging.basicConfig(level=logging.INFO, format="[%(levelname)s] %(message)s")
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    p = argparse.ArgumentParser(description="原稿の崩れを検査し、ローカル LLM で直す")
    p.add_argument("path")
    p.add_argument("--profile", required=True, choices=sorted(REQUIRED))
    p.add_argument("--fix", action="store_true", help="ローカル LLM で直す（省略時は検査だけ）")
    p.add_argument("--out", help="直した原稿の保存先")
    p.add_argument("--report", help="報告（JSON）の保存先")
    args = p.parse_args()
    src = Path(args.path).read_text(encoding="utf-8")
    text, rep = repair(src, args.profile, use_llm=args.fix)
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
    if args.report:
        Path(args.report).write_text(json.dumps(rep.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"見つかった: {len(rep.issues)} / 直した: {len(rep.fixed)} / 残った: {len(rep.remaining)} / 直せない: {len(rep.fatal)}")
    for k in ("issues", "fixed", "remaining", "fatal"):
        for x in getattr(rep, k):
            print(f"  [{k}] {x}")
    sys.exit(0 if rep.ok else 2)


if __name__ == "__main__":
    main()
