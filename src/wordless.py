"""挿絵・4コマ漫画に文字を入れないための、プロンプトの下ごしらえ。

2026-12-06 利用者指示。蒸留版 FLUX.2 klein（guidance 1.0）は否定語（negative_prompt）が効かず、
「黒板の数式」「ポスター」「カレンダー」「画面に表示されたサイト」など、文字を含む物が
場面の説明に入っていると、文字らしき模様を描いてしまう（同じ seed で比べて確認）。
そこで (1) 文字を含む物を、無地の物へ言い換え、(2) 末尾に「文字なし」の指示を付ける。

この小さなモジュールは 4 リポジトリ（neo-sf-aozora / rikejo-science-novel / solve-school-problems /
cybersecurity-novel）で同じ内容にしてある。変えるときは 4 つとも揃えること。
"""
import re

TAIL = (
    ", completely wordless illustration: absolutely no text, no letters, no words, no numbers, "
    "no speech bubbles, no captions, no signs, no posters with writing, no labels, "
    "no screens or papers showing writing, no logos or watermarks, "
    "plain furniture drawers with no label plates or tags, plain ID badges and name cards with no markings, "
    "books and binders with plain blank spines, bare plain walls with nothing pinned or posted on them, "
    "no notice sheets, no signposts, no street signs, no signboards"
)

_BOARD = r"(?:black|white|green|chalk)\s?board"

# (パターン, 置き換え)。上から順に適用する。
_RULES = [
    # 黒板・ホワイトボード（数式や書き込みの描写ごと、無地に）
    (_BOARD + r"(?:\s+(?:full of|covered (?:in|with)|filled with|with|showing|displaying)\s+[^,.;]+)?",
     "plain clean blank dark-green board with nothing drawn on it"),
    # 掲示板・ポスター・カレンダー
    (r"\b(?:notice|bulletin|message)\s+boards?\b(?:\s+(?:with|full of|covered (?:in|with))\s+[^,.;]+)?",
     "plain empty cork board"),
    (r"\bposters?\b(?:\s+(?:with|showing|displaying)\s+[^,.;]+)?", "plain abstract painting"),
    (r"\b(?:wall |desk )?calendars?\b", "plain wall clock"),
    # 画面・書類（表示内容の描写を、抽象的なグラデーションへ）
    (r"\b(?:laptop|computer|monitor|tablet|smartphone|phone|tv|projector)?\s*screens?\s+(?:showing|displaying|with|full of)\s+[^,.;]+",
     "screen glowing with a soft abstract colorful gradient"),
    # 研究室のモニター・ホログラム・ダッシュボード（4コマで文字らしき表示が出た。2026-12-06 実測）。panel は 4コマのコマと紛れるので含めない
    (r"\b(?:holographic |holographic-|hologram |digital |large |wall-mounted )?(?:displays?|monitors?|dashboards?|readouts?|holograms?|control screens?|data screens?)\b(?:\s+(?:showing|displaying|with|full of|of)\s+[^,.;]+)?",
     "glowing screen showing a soft abstract colorful gradient"),
    (r"\b(?:graphs?|charts?|plots?|waveforms?|oscilloscope traces?|data curves?)\b(?:\s+(?:with|showing|of)\s+[^,.;]+)?",
     "smooth glowing curves on a plain dark background"),
    (r"\b(?:open )?(?:documents?|papers?|worksheets?|report cards?|forms?|spreadsheets?|slides?)\b(?:\s+(?:with|full of|covered (?:in|with)|showing)\s+[^,.;]+)?",
     "closed plain folder"),
    # 書類は描かせると中身を書いてしまう（2026-12-06 実測）ので、閉じたフォルダーにして書き込みが見えない形にする
    (r"\b(?:stacks?|piles?|bundles?|sheets?) of (?:closed plain folders?)",
     "few closed plain folders"),
    # 書き込み・文字そのもの
    (r"\b(?:handwritten |chalk )?(?:equations?|formulas?|diagrams? with labels|handwriting|writing|notes|source code|code|qr codes?|barcodes?|graphs? with labels)\b",
     "plain shapes"),
    (r"\b(?:text|letters|words|kanji|characters|typography|captions?|subtitles?)\b", ""),
    # 看板・ラベル・表紙
    (r"\b(?:signs?|signage|banners?|labels?|stickers?|name ?tags?|nameplates?)\b", "plain panel"),
    (r"\b(?:book|notebook|textbook|binder)\s+covers?\b", "plain blank cover"),
    (r"\bspeech (?:bubbles?|balloons?)\b|\bdialogue (?:bubbles?|balloons?)\b|\bthought bubbles?\b", ""),
]


def scrub(prompt: str) -> str:
    """文字を含む物の描写を、無地の物へ言い換える。"""
    p = prompt or ""
    for pat, rep in _RULES:
        p = re.sub(pat, rep, p, flags=re.IGNORECASE)
    p = re.sub(r"\s{2,}", " ", p)
    p = re.sub(r"(?:\s*,\s*){2,}", ", ", p)
    p = re.sub(r"\s+([,.])", r"\1", p)
    return p.strip(" ,")


def wordless_prompt(prompt: str) -> str:
    """下ごしらえ（scrub）をして、末尾に「文字なし」の指示を付ける。"""
    already = "completely wordless illustration" in (prompt or "")
    p = scrub(prompt)
    return p if already else p.rstrip(" .,") + TAIL
