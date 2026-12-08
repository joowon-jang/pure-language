"""pure-language engine: language detection and mixed-language leak cleaning.

Pure standard-library Python, shared by every adapter (Hermes plugin, Claude
Code and Codex hooks). Nothing in here talks to a model or a host: the one
model-dependent step, rewriting lines the local rules cannot fix, is passed in
as a ``rewriter`` callable by the adapter.

Public API
  detect_language(text) -> code | None
  resolve_turn(memo, session_key, message, default="en") -> (target, allowed, skip)
  guard_for(target, allowed) -> str
  clean(text, ..., rewriter=None) -> (cleaned_text, hits)
  leaks(text, ...) -> hits that would be reported (no rewriting)
  rewrite_instructions(target, allowed, sample, lines=()) / REWRITE_SCHEMA
  channel_context(message) -> the channel history a gateway put above the message
  write_log(path, session_id, hits)
  check_artifact(new_text, old_text="", path="", allowed=frozenset()) -> artifact hits
  extract_artifact_edits(tool_name, tool_input) -> [(path, new_text, old_text)]
  artifact_feedback(hits, path="", target="ko") -> str
"""

import json
import logging
import os
import re
import threading
import time

log = logging.getLogger(__name__)

_REWRITE_CACHE = {}         # (target, allowed, line) -> rewritten line
_CACHE_LOCK = threading.Lock()
_CACHE_MAX = 500

_GUARD = (
    "[출력 규칙] 진행 설명까지 모두 한국어로 쓴다. 외국어 용어는 반드시 한국어로 옮겨 쓴다. "
    "원문이 꼭 필요하면 처음 한 번만 한국어 뒤 괄호 안 백틱으로 덧붙인다. 예: 내정 취소(`内定取消し`). "
    "원문을 한국어 대신 쓰거나, 한국어 문장에 외국어 단어를 붙여 쓰지 않는다(`日本の採用에서는`, `legally 검토`처럼 쓰지 않는다). "
    "외국어 자료를 읽었거나 붙여넣은 출력이 외국어여도 답변 언어는 바꾸지 않는다. "
    "코드, 명령, 경로, 고유명사, 약어는 그대로 둔다."
)

# ------------------------------------------------------------------ data
_HERE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
try:
    with open(os.path.join(_HERE, "hanja_ko.json"), encoding="utf-8") as _fh:
        _READ = json.load(_fh)
except (OSError, ValueError) as _exc:  # plugin still works, just without readings
    log.warning("pure-language: hanja table unavailable: %s", _exc)
    _READ = {}

_CJK_RE = re.compile("[\u3040-\u30FF\u3400-\u4DBF\u4E00-\u9FFF\uF900-\uFAFF]+")
_KANA_RE = re.compile("[\u3040-\u30FF]")
# Chinese grammar/colloquial characters: a char-by-char reading would be nonsense
_ZH_FUNC = set("的了吗吧呢啊么们这那哪是在和与就都也还很没不被把给让从对着过得地个些吗嘛呀啥咱您俺它她他我你")
_PUNCT_MAP = {'、': ', ', '。': '. ', '「': '"', '」': '"', '『': '"', '』': '"', '〈': '<', '〉': '>', '【': '[', '】': ']', '・': '·', '々': '', '！': '!', '？': '?', '：': ':', '；': ';', '，': ',', '（': '(', '）': ')', '％': '%', '＃': '#', '＄': '$', '＊': '*', '－': '-', '／': '/', '＼': '\\', '＾': '^', '｀': '`', '｛': '{', '｝': '}', '～': '~', '〜': '~'}
_WORDS = {'中小企业': '중소기업', '中小企業': '중소기업', '企業': '기업', '比价': '비교', '比價': '비교', '会社': '회사', '内定': '내정', '先日': '전날', '検讨': '검토', '检讨': '검토', '検討': '검토', '面接': '면접', '面談': '면담', '面谈': '면담', '待遇': '대우', '提示': '제시', '条件': '조건', '連絡': '연락', '联络': '연락', '確認': '확인', '确认': '확인', '返信': '회신', '回复': '회신', '答复': '답변', '回答': '답변', '入社': '입사', '入职': '입사', '退社': '퇴사', '离职': '퇴사', '退职': '퇴직', '辞职': '사직', '代表': '대표', '会计': '회계', '会計': '회계', '経理': '회계', '人事': '인사', '经验': '경험', '經驗': '경험', '实绩': '실적', '実績': '실적', '实际': '실제', '実際': '실제', '手续': '수속', '手続': '절차', '决定': '결정', '协定': '합의', '协商': '협의', '協商': '협의', '谈判': '협상', '談判': '협상', '要求': '요구', '说明': '설명', '説明': '설명', '明确': '명확히', '明確': '명확히', '印象': '인상', '意思': '의사', '现在': '현재', '現在': '현재', '时间': '시간', '時間': '시간', '一般': '일반', '通常': '통상', '可能': '가능', '有效': '유효', '问题': '문제', '問題': '문제', '日本': '일본', '韩国': '한국', '韓國': '한국', '薪资': '급여', '工資': '급여', '薪酬': '보수', '基本': '기본', '正当': '정당', '混入': '혼입', '幅': '폭', '尽早': '조속히', '最常见的': '가장 흔한', '特有': '특유', '試用期間': '수습 기간', '试用期': '수습 기간', '賞与': '상여', '奖金': '상여', '残業': '잔업', '加班': '초과 근무', '履歴書': '이력서', '職務経歴書': '경력 기술서', '求人票': '구인 공고', '書類選考': '서류 전형', '内定通知書': '내정 통지서', '内定取消': '내정 취소', '内定辞退': '내정 사퇴', '健康診断書': '건강 진단서', '経験': '경험', '給与': '급여', '年収': '연봉', '相談': '상담', '交渉': '협상', '調整': '조정', '期間': '기간', '契約': '계약', '労働': '노동', '雇用': '고용', '採用': '채용', '中途': '경력', '新卒': '신입', '一般的': '일반적', '様': '님', '收件箱': '받은편지함', '收件函': '받은편지함', '收件盒': '받은편지함', '收件': '수신', '发件箱': '보낸편지함', '發件箱': '보낸편지함', '发件': '발신', '發件': '발신', '邮箱': '메일함', '郵箱': '메일함', '邮件': '메일', '郵件': '메일'}
_WORD_RE = re.compile("|".join(re.escape(k) for k in sorted(_WORDS, key=len, reverse=True)))

# a period ends the word only at a sentence end ("legally."), not in "file.txt"
_LATIN_RE = re.compile(r"(?<![A-Za-z0-9_./\\:@#%=&?+~-])([A-Za-z]{2,})(?![A-Za-z0-9_/\\:@#%=&?+~-]|\.[A-Za-z0-9_])")
_LATIN_CONTRACTION_RE = re.compile(r"(?<![A-Za-z0-9_./\\:@#%=&?+~'-])([A-Za-z]{2,}(?:'[A-Za-z]+)?)(?![A-Za-z0-9_/\\:@#%=&?+~'-]|\.[A-Za-z0-9_])")
_HANGUL_CH = re.compile("[\uAC00-\uD7A3]")
_LATIN_ALLOW = {
    "git", "npm", "npx", "pnpm", "yarn", "pip", "uv", "python", "node", "deno", "bun",
    "json", "yaml", "toml", "csv", "xml", "http", "https", "url", "uri", "api", "sdk",
    "cli", "gui", "ui", "ux", "css", "scss", "html", "js", "ts", "jsx", "tsx", "sql",
    "db", "id", "pc", "ok", "vs", "kg", "km", "cm", "mm", "ms", "px", "kb", "mb", "gb",
    "app", "web", "docker", "kubernetes", "react", "vue", "svelte", "nextjs", "vite",
    "webpack", "eslint", "github", "gitlab", "linux", "windows", "macos", "ios",
    "android", "chrome", "vscode", "hermes", "dodo", "agy", "orca", "discord", "gmail",
    "slack", "pdf", "md", "py", "exe", "dll", "ssh", "ip", "dns", "ssl", "tls", "jwt",
    "oauth", "cpu", "gpu", "ram", "ssd", "usb", "bios", "os", "aws", "gcp", "azure",
}
# Capitalized words that are also product / language names
_PROPER_COLLIDE = {"go", "swift", "rust", "ruby", "apple", "notion", "next", "line", "office",
                   "word", "excel", "teams", "edge", "safari", "opera", "spring", "flutter",
                   "express", "unity", "figma", "jira", "zoom", "amazon", "target", "visa"}
_LATIN_WORDS = {'weight': '비중', 'gave': '줬', 'give': '주', 'log': '기록', 'logs': '기록', 'check': '확인', 'update': '갱신', 'issue': '문제', 'point': '요점', 'focus': '초점', 'risk': '위험', 'case': '경우', 'level': '수준', 'range': '범위', 'base': '기준', 'target': '목표', 'option': '선택지', 'timing': '시점', 'deadline': '기한', 'schedule': '일정', 'process': '절차', 'step': '단계', 'detail': '세부', 'details': '세부 사항', 'result': '결과', 'impact': '영향', 'value': '가치', 'salary': '연봉', 'bonus': '상여', 'offer': '제안', 'negotiation': '협상', 'signal': '신호', 'tip': '요령', 'however': '다만', 'because': '때문에', 'actually': '실제로', 'basically': '기본적으로', 'maybe': '아마', 'really': '정말', 'very': '매우', 'also': '또한', 'just': '그냥', 'only': '오직', 'first': '먼저', 'then': '그다음', 'next': '다음', 'finally': '마지막으로', 'good': '좋은', 'bad': '나쁜', 'important': '중요한', 'simple': '단순한', 'safe': '안전한', 'fast': '빠른', 'slow': '느린', 'easy': '쉬운', 'coming': '도착', 'pending': '대기 중', 'done': '완료', 'fix': '수정'}
_LATIN_VERB_STEMS = {"gave", "give", "fix"}   # replacements that already act as verb stems
_LATIN_COMMON = set(_LATIN_WORDS) | set(['a', 'about', 'after', 'again', 'all', 'already', 'always', 'an', 'and', 'any', 'are', 'as', 'at', 'be', 'been', 'before', 'big', 'boss', 'but', 'by', 'can', 'company', 'could', 'did', 'do', 'does', 'each', 'even', 'every', 'few', 'for', 'from', 'get', 'go', 'got', 'had', 'has', 'have', 'he', 'her', 'here', 'high', 'his', 'how', 'if', 'in', 'into', 'is', 'it', 'its', 'job', 'know', 'later', 'less', 'likely', 'long', 'low', 'made', 'make', 'many', 'may', 'me', 'might', 'money', 'more', 'most', 'much', 'must', 'my', 'need', 'never', 'new', 'no', 'not', 'now', 'of', 'often', 'old', 'on', 'or', 'other', 'our', 'over', 'own', 'pay', 'people', 'probably', 'right', 'same', 'see', 'she', 'short', 'should', 'small', 'so', 'some', 'soon', 'still', 'such', 'sure', 'take', 'team', 'than', 'that', 'the', 'them', 'there', 'these', 'they', 'thing', 'things', 'think', 'this', 'those', 'time', 'to', 'under', 'use', 'used', 'usually', 'want', 'was', 'way', 'we', 'well', 'went', 'were', 'what', 'when', 'which', 'while', 'who', 'why', 'will', 'with', 'work', 'would', 'wrong', 'yes', 'you', 'your'])

_PARTICLE_RE = re.compile(r"^(으로|이랑|이|가|은|는|을|를|과|와|로|랑)(?=$|[\s.,!?;:)\]\"'~…·*_])")
_PAIR = {"이": ("이", "가"), "가": ("이", "가"), "은": ("은", "는"), "는": ("은", "는"),
         "을": ("을", "를"), "를": ("을", "를"), "과": ("과", "와"), "와": ("과", "와"),
         "으로": ("으로", "로"), "로": ("으로", "로"), "이랑": ("이랑", "랑"), "랑": ("이랑", "랑")}
_VERBAL_RE = re.compile(r"^(는데|는지|는다|는|고|면|지만|니까|다|서|도록|려|며|겠|었|았|자|게|기)")
# Unambiguous Korean predicate endings glued straight onto an all-caps fragment
# (ECONOM합니다, VERIFY했다, OPTIMIZE하는, ECONOM적인). Particles (을/를/은/는/이/가/...)
# and compound nouns (CASE문, CORS적용, DHCP할당, OECD한국, AST해석) must NOT match.
_CAPS_PRED_RE = re.compile(
    r"^(?:"
    r"하(?:다|고|며|면|지|게|니|는|여|였|겠|시|셔|셨|세|십|죠|네|군|더|려|도록"
    r"|기(?=$|[\s.,!?;:)\]\"'~…·*_]|에|는|가|를|도|만)"
    r"|자(?=$|[\s.,!?;:)\]\"'~…·*_]))"
    r"|합(?:니다|니까|시다)"
    r"|해(?:요|서|야|도|라|봐|주|줘|줄|졌|진|(?=$|[\s.,!?;:)\]\"'~…·*_]))"
    r"|했"
    r"|한다|(?:한|할|함)(?=$|[\s.,!?;:)\]\"'~…·*_])"
    r"|되(?:다|고|며|면|지|게|니|는|어|었|겠|시|셔|셨|세|십|죠|네|군|더|려|도록"
    r"|기(?=$|[\s.,!?;:)\]\"'~…·*_]|에|는|가|를|도|만))"
    r"|됩(?:니다|니까|시다)"
    r"|돼(?:요|서|야|도|라|(?=$|[\s.,!?;:)\]\"'~…·*_]))"
    r"|됐"
    r"|된다|(?:된|될|됨)(?=$|[\s.,!?;:)\]\"'~…·*_])"
    r"|적(?:인|입|이|으로|임|일|(?=$|[\s.,!?;:)\]\"'~…·*_]))"
    r"|스럽|스러(?:워|운|우|웠|울|움)|스런"
    r"|는데|는지|는다"
    r")"
)

_INLINE_CODE = re.compile(r"``(?:[^`\n]|`(?!\x60)){1,200}``|`[^`\n]+`")
_FENCE_OPEN_RE = re.compile(r"^[ \t]*(`{3,}|~{3,})([^\r\n]*)$")
_FENCE_CLOSE_RE = re.compile(r"^[ \t]*(`{3,}|~{3,})[ \t]*$")
_INDENT_CODE_RE = re.compile(r"^(?: {4}|\t)(?![ \t]*(?:[-*+>][ \t]|\d+[.)][ \t]))")
_BLOCK_CODE_RE = re.compile(
    r"(^[ \t]*(?:```|~~~)[^\r\n]*\r?\n.*?^[ \t]*(?:```|~~~)[ \t]*\r?$"
    r"|^[ \t]*(?:```|~~~).*\Z"
    r"|(?:^(?: {4}|\t)(?![ \t]*(?:[-*+>][ \t]|\d+[.)][ \t]))[^\n]*\n?)+)",
    re.S | re.M,
)
_CODE_RE = re.compile(
    r"(^[ \t]*(?:```|~~~)[^\r\n]*\r?\n.*?^[ \t]*(?:```|~~~)[ \t]*\r?$"
    r"|^[ \t]*(?:```|~~~).*\Z"
    r"|(?:^(?: {4}|\t)(?![ \t]*(?:[-*+>][ \t]|\d+[.)][ \t]))[^\n]*\n?)+"
    r"|``(?:[^`\n]|`(?!\x60)){1,200}``|`[^`\n]+`)",
    re.S | re.M,
)


def _split_code_blocks(text):
    """Split markdown ``text`` into alternating ``[prose, code, prose, ...]`` chunks.

    Honors CommonMark fence characters and lengths (``~~~`` may contain `` ``` ``,
    and four backticks may contain three) as well as CRLF line endings."""
    if not text:
        return [""]
    parts = [""]
    fence = None
    in_indent = False
    for raw in re.findall(r"[^\n]*\n|[^\n]+", text):
        line = raw[:-1] if raw.endswith("\n") else raw
        if line.endswith("\r"):
            line = line[:-1]
        if fence is not None:
            parts[-1] += raw
            m = _FENCE_CLOSE_RE.match(line)
            if m and m.group(1)[0] == fence[0] and len(m.group(1)) >= fence[1]:
                fence = None
                parts.append("")
            continue
        m = _FENCE_OPEN_RE.match(line)
        if m and (m.group(1)[0] == "~" or "`" not in m.group(2)):
            if in_indent:
                parts[-1] += raw
                in_indent = False
            else:
                parts.append(raw)
            fence = (m.group(1)[0], len(m.group(1)))
        elif _INDENT_CODE_RE.match(line):
            if in_indent:
                parts[-1] += raw
            else:
                parts.append(raw)
                in_indent = True
        else:
            if in_indent:
                in_indent = False
                parts.append(raw)
            else:
                parts[-1] += raw
    return parts


def _strip_code(text):
    return _INLINE_CODE.sub(" ", " ".join(_split_code_blocks(text or "")[::2]))
# Pasted terminal / log material: prompts, continuation marks, ANSI colour codes,
# stack traces, timestamps. Such lines are not anyone's prose in any language.
_TERM_PROMPT_RE = re.compile(
    r"^\s*(?:PS\s+[A-Za-z]:[\\/][^>\n]*>"          # PowerShell
    r"|[A-Za-z]:[\\/][^>\n<|\"]*>(?!>)"            # cmd.exe
    r"|(?:\d+:\s*)?[a-z]{1,3}d>"                    # WinDbg kd> / 0:000>
    r"|\d+:\d+>"                                    # cdb 0:000>
    r"|>>>?(?:\s|$)|\.\.\.\s"                       # python, PowerShell continuation
    r"|[\w.-]+@[\w.-]+(?::[^\n$#]*)?[$#%](?:\s|$)"  # user@host:~$
    r"|[$%]\s+\S)")                                 # $ command
_TERM_MISC_RE = re.compile(
    r"\x1b\[|\[\d{1,3}(?:;\d{1,3})*m|"              # ANSI colour codes (raw or stripped ESC)
    r"^\s*Traceback \(most recent call last\)|^\s*File \"[^\"]+\", line \d+|"
    r"^\s*at [\w.$<>]+\(.*\)\s*$|^\s*[\w.]+(?:Error|Exception|Warning)(?::|$)|"
    r"^\s*\[?\d{4}-\d\d-\d\d[ T]\d\d:\d\d|^\s*\d\d:\d\d:\d\d[.,]\d+|"
    r"^\s*(?:ERR|ERROR|WARN|WARNING|INFO|DEBUG|FATAL)[\]:\s]|"
    r"^\s*[+-]{3} [ab]/|^@@ ")


def is_technical(line):
    """True for a pasted terminal, log or stack-trace line (never prose to fix)."""
    if not line or not line.strip():
        return False
    if _TERM_PROMPT_RE.match(line) or _TERM_MISC_RE.search(line):
        return True
    body = line.strip()
    if re.search("[\uAC00-\uD7A3\u3040-\u30FF\u4E00-\u9FFF]", body) or len(body) < 12:
        return False
    sym = len(re.findall(r"[\\/|<>{}\[\]=$*;:_@#%^~`\"'()0-9.-]", body))
    return sym * 10 >= len(body.replace(" ", "")) * 4       # 40%+ symbols / digits


_NON_LATIN_LETTER = re.compile("[\u0370-\u1FFF\u3040-\u30FF\u3400-\u9FFF\uAC00-\uD7A3]")


def technical_lines(lines):
    """Indexes of terminal / log lines. A shell prompt line starts a block: the
    command's output follows it (often plain English: banners, status text), so
    every line after it counts as output until a line in another script or a
    question ends the block."""
    tech, block = set(), False
    for i, line in enumerate(lines):
        if _TERM_PROMPT_RE.match(line or ""):
            block = True
            tech.add(i)
            continue
        if block and line.strip() and (_NON_LATIN_LETTER.search(line) or line.rstrip().endswith("?")):
            block = False
        if block or is_technical(line):
            tech.add(i)
    return tech


def strip_technical(text):
    lines = (text or "").splitlines()
    tech = technical_lines(lines)
    return "\n".join(l for i, l in enumerate(lines) if i not in tech)


_FOREIGN_ASK_RE = re.compile(
    r"(일본어|영어|영문|중국어|한자|원문)[^\n]{0,15}?(작성|써|쓰|번역|초안|만들|보내|준비|표현|예시|문구|메일|그대로)"
    r"|번역해|외국어 허용"
)
_state = {}



# ------------------------------------------------------------ language model
try:
    with open(os.path.join(_HERE, "ja_kanji.txt"), encoding="utf-8") as _fh:
        _JA_HAN = set(_fh.read())
except OSError:
    _JA_HAN = set()

_HANGUL_RUN = re.compile("[\uAC00-\uD7A3\u1100-\u11FF\u3130-\u318F]+")
_KANA_RUN = re.compile("[\u3040-\u30FF\u31F0-\u31FF]+")
_HAN_RUN = re.compile("[\u3400-\u4DBF\u4E00-\u9FFF\uF900-\uFAFF]+")


# ------------------------------------------------------------ language table
# code: (English name, Korean name, native names, script, stopwords for Latin/Cyrillic ID)
_LANGS = {
    "ko": ("Korean", "한국어", ["한국어", "한글", "우리말", "韓国語", "韩语", "韓語", "韩文"], "hangul", ""),
    "ja": ("Japanese", "일본어", ["일어", "日本語", "日语", "日語", "日文"], "ja", ""),
    "zh": ("Chinese", "중국어", ["중문", "中国語", "中文", "汉语", "漢語", "华语", "普通话"], "han", ""),
    "en": ("English", "영어", ["영문", "英語", "英语", "英文"], "latin",
           "the and is are you what how why can please this that with for does my of it be would should have which"),
    "es": ("Spanish", "스페인어", ["Español", "Castellano", "スペイン語", "西班牙语"], "latin",
           "el la los las que de y es por para cómo qué una un del se no con está son pero muy"),
    "fr": ("French", "프랑스어", ["불어", "Français", "フランス語", "法语"], "latin",
           "le la les est et que pour une des comment pourquoi je vous nous pas avec dans sur ce sont"),
    "de": ("German", "독일어", ["Deutsch", "ドイツ語", "德语"], "latin",
           "der die das und ist nicht wie warum ich ein eine mit auf für sie es den dem sind auch"),
    "pt": ("Portuguese", "포르투갈어", ["Português", "ポルトガル語", "葡萄牙语"], "latin",
           "o os as que não como por uma é você para com do da em um são mas muito"),
    "it": ("Italian", "이탈리아어", ["Italiano", "イタリア語", "意大利语"], "latin",
           "il lo la gli le che di è per come perché una non con sono del della anche questo"),
    "nl": ("Dutch", "네덜란드어", ["Nederlands", "オランダ語", "荷兰语"], "latin",
           "de het een en is van dat niet hoe waarom ik je met voor zijn op ook wat"),
    "sv": ("Swedish", "스웨덴어", ["Svenska", "スウェーデン語", "瑞典语"], "latin",
           "och är att det som en på jag inte med för hur varför vad har den"),
    "da": ("Danish", "덴마크어", ["Dansk", "デンマーク語", "丹麦语"], "latin",
           "og er at det som en på jeg ikke med for hvordan hvorfor hvad har den"),
    "no": ("Norwegian", "노르웨이어", ["Norsk", "ノルウェー語", "挪威语"], "latin",
           "og er at det som en på jeg ikke med for hvordan hvorfor hva har den"),
    "fi": ("Finnish", "핀란드어", ["Suomi", "フィンランド語", "芬兰语"], "latin",
           "ja on ei että se mitä miten miksi minä sinä olen kanssa tämä mutta"),
    "pl": ("Polish", "폴란드어", ["Polski", "ポーランド語", "波兰语"], "latin",
           "i w nie się na jest że to jak dlaczego z do co ale czy dla"),
    "cs": ("Czech", "체코어", ["Čeština", "チェコ語", "捷克语"], "latin",
           "a je v se na že to jak proč s do co ale není jsem pro"),
    "ro": ("Romanian", "루마니아어", ["Română", "ルーマニア語", "罗马尼亚语"], "latin",
           "și este în nu că pe cu la ce cum de ce pentru sunt dar"),
    "hu": ("Hungarian", "헝가리어", ["Magyar", "ハンガリー語", "匈牙利语"], "latin",
           "és a az hogy nem egy van is mit miért hogyan meg de ez"),
    "tr": ("Turkish", "터키어", ["튀르키예어", "Türkçe", "トルコ語", "土耳其语"], "latin",
           "ve bir bu da de ne için nasıl neden ben sen değil ile çok mi mı"),
    "id": ("Indonesian", "인도네시아어", ["Bahasa Indonesia", "インドネシア語", "印尼语"], "latin",
           "dan yang di ini itu tidak dengan untuk apa bagaimana mengapa saya anda adalah ada"),
    "ms": ("Malay", "말레이어", ["Bahasa Melayu", "マレー語", "马来语"], "latin",
           "dan yang di ini itu tidak dengan untuk apa bagaimana kenapa saya awak adalah ialah"),
    "tl": ("Filipino", "필리핀어", ["타갈로그어", "Tagalog", "フィリピン語", "菲律宾语"], "latin",
           "ang ng sa mga at ay na hindi ko ka ito paano bakit ano"),
    "vi": ("Vietnamese", "베트남어", ["Tiếng Việt", "ベトナム語", "越南语"], "latin",
           "và là của có không được cho này một những tôi bạn như thế nào tại sao"),
    "sw": ("Swahili", "스와힐리어", ["Kiswahili", "スワヒリ語", "斯瓦希里语"], "latin",
           "na ya wa ni kwa za la katika hii hiyo jinsi kwa nini mimi wewe"),
    "ru": ("Russian", "러시아어", ["Русский", "ロシア語", "俄语"], "cyrillic",
           "и в не на что как почему я ты это с по для но он она"),
    "uk": ("Ukrainian", "우크라이나어", ["Українська", "ウクライナ語", "乌克兰语"], "cyrillic",
           "і в не на що як чому я ти це з по для але він вона"),
    "bg": ("Bulgarian", "불가리아어", ["Български", "ブルガリア語", "保加利亚语"], "cyrillic",
           "и в не на че как защо аз ти това с по за но той тя е"),
    "sr": ("Serbian", "세르비아어", ["Српски", "セルビア語", "塞尔维亚语"], "cyrillic",
           "и у не на да како зашто ја ти ово са по за али он она је"),
    "kk": ("Kazakh", "카자흐어", ["Қазақша", "カザフ語", "哈萨克语"], "cyrillic",
           "және бұл мен сен не қалай неге үшін бар емес"),
    "mn": ("Mongolian", "몽골어", ["Монгол", "モンゴル語", "蒙古语"], "cyrillic",
           "ба бол энэ тэр би чи юу яаж яагаад байна биш"),
    "el": ("Greek", "그리스어", ["Ελληνικά", "ギリシャ語", "希腊语"], "greek", ""),
    "ar": ("Arabic", "아랍어", ["العربية", "アラビア語", "阿拉伯语"], "arabic", ""),
    "fa": ("Persian", "페르시아어", ["فارسی", "ペルシア語", "波斯语"], "arabic", ""),
    "ur": ("Urdu", "우르두어", ["اردو", "ウルドゥー語", "乌尔都语"], "arabic", ""),
    "he": ("Hebrew", "히브리어", ["עברית", "ヘブライ語", "希伯来语"], "hebrew", ""),
    "hi": ("Hindi", "힌디어", ["हिन्दी", "हिंदी", "ヒンディー語", "印地语"], "devanagari", ""),
    "mr": ("Marathi", "마라티어", ["मराठी"], "devanagari", ""),
    "ne": ("Nepali", "네팔어", ["नेपाली"], "devanagari", ""),
    "bn": ("Bengali", "벵골어", ["বাংলা", "ベンガル語", "孟加拉语"], "bengali", ""),
    "pa": ("Punjabi", "펀자브어", ["ਪੰਜਾਬੀ"], "gurmukhi", ""),
    "gu": ("Gujarati", "구자라트어", ["ગુજરાતી"], "gujarati", ""),
    "ta": ("Tamil", "타밀어", ["தமிழ்", "タミル語", "泰米尔语"], "tamil", ""),
    "te": ("Telugu", "텔루구어", ["తెలుగు"], "telugu", ""),
    "kn": ("Kannada", "칸나다어", ["ಕನ್ನಡ"], "kannada", ""),
    "ml": ("Malayalam", "말라얄람어", ["മലയാളം"], "malayalam", ""),
    "si": ("Sinhala", "싱할라어", ["සිංහල"], "sinhala", ""),
    "th": ("Thai", "태국어", ["ภาษาไทย", "ไทย", "タイ語", "泰语"], "thai", ""),
    "lo": ("Lao", "라오어", ["ລາວ"], "lao", ""),
    "my": ("Burmese", "미얀마어", ["버마어", "မြန်မာ", "ミャンマー語", "缅甸语"], "myanmar", ""),
    "km": ("Khmer", "크메르어", ["캄보디아어", "ខ្មែរ", "クメール語", "高棉语"], "khmer", ""),
    "ka": ("Georgian", "조지아어", ["ქართული", "ジョージア語", "格鲁吉亚语"], "georgian", ""),
    "hy": ("Armenian", "아르메니아어", ["Հայերեն", "アルメニア語", "亚美尼亚语"], "armenian", ""),
    "am": ("Amharic", "암하라어", ["አማርኛ", "アムハラ語", "阿姆哈拉语"], "ethiopic", ""),
    "bo": ("Tibetan", "티베트어", ["བོད་ཡིག", "チベット語", "藏语"], "tibetan", ""),
}
LANG_NAMES = {k: v[0] for k, v in _LANGS.items()}
_KO_NAMES = {k: v[1] for k, v in _LANGS.items()}
_LANG_SCRIPT = {k: v[3] for k, v in _LANGS.items()}
_STOP = {k: set(v[4].split()) for k, v in _LANGS.items() if v[4]}
_ALIASES = {k: [v[0], v[1]] + v[2] for k, v in _LANGS.items()}
# codes people write for a language that are not its ISO 639-1 code
_CODE_ALIASES = {"jp": "ja", "kr": "ko", "cn": "zh", "iw": "he", "in": "id", "nb": "no", "nn": "no",
                 "fil": "tl", "kor": "ko", "jpn": "ja", "zho": "zh", "chi": "zh", "eng": "en"}
_NAME_TO_CODE = {n.casefold(): k for k, names in _ALIASES.items() for n in names}


def normalize_language(value, default="en"):
    """A language setting as one of the table's codes: ``ko-KR`` and ``ko_kr`` → ``ko``,
    ``korean`` and ``한국어`` → ``ko``, ``jp`` → ``ja``. Anything else is ``default``:
    an unknown code would make every reply look like the wrong language."""
    if not isinstance(value, str) or not value.strip():
        return default
    v = value.strip().casefold()
    if v in _LANGS:
        return v
    if v in _CODE_ALIASES:
        return _CODE_ALIASES[v]
    if v in _NAME_TO_CODE:
        return _NAME_TO_CODE[v]
    head = re.split(r"[-_]", v, maxsplit=1)[0]
    if head != v:
        return normalize_language(head, default)
    return default

# script ranges (letters only); hangul/ja/han handled by the dedicated regexes
_SCRIPT_RANGES = {
    "cyrillic": "\u0400-\u04FF\u0500-\u052F", "greek": "\u0370-\u03FF\u1F00-\u1FFF",
    "arabic": "\u0600-\u06FF\u0750-\u077F\u08A0-\u08FF\uFB50-\uFDFF\uFE70-\uFEFF",
    "hebrew": "\u0590-\u05FF\uFB1D-\uFB4F", "devanagari": "\u0900-\u097F", "bengali": "\u0980-\u09FF",
    "gurmukhi": "\u0A00-\u0A7F", "gujarati": "\u0A80-\u0AFF", "tamil": "\u0B80-\u0BFF",
    "telugu": "\u0C00-\u0C7F", "kannada": "\u0C80-\u0CFF", "malayalam": "\u0D00-\u0D7F",
    "sinhala": "\u0D80-\u0DFF", "thai": "\u0E00-\u0E7F", "lao": "\u0E80-\u0EFF",
    "tibetan": "\u0F00-\u0FFF", "myanmar": "\u1000-\u109F", "georgian": "\u10A0-\u10FF\u1C90-\u1CBF",
    "ethiopic": "\u1200-\u139F", "khmer": "\u1780-\u17FF", "armenian": "\u0530-\u058F",
}
_SCRIPT_RE = {s: re.compile("[%s]+" % r) for s, r in _SCRIPT_RANGES.items()}
_SCRIPT_DEFAULT = {"cyrillic": "ru", "greek": "el", "arabic": "ar", "hebrew": "he", "devanagari": "hi",
                   "bengali": "bn", "gurmukhi": "pa", "gujarati": "gu", "tamil": "ta", "telugu": "te",
                   "kannada": "kn", "malayalam": "ml", "sinhala": "si", "thai": "th", "lao": "lo",
                   "tibetan": "bo", "myanmar": "my", "georgian": "ka", "ethiopic": "am",
                   "khmer": "km", "armenian": "hy"}

# distinctive English words: a hit inside another Latin-script language is a leak
_EN_DISTINCT = {"the", "and", "however", "because", "actually", "which", "would", "should", "could",
                "this", "that", "these", "those", "with", "without", "really", "very", "although",
                "therefore", "basically", "usually", "probably", "maybe", "anyway", "though",
                "whether", "while", "where", "when", "what", "why", "how", "there", "their", "they",
                "have", "has", "been", "being", "will", "can't", "don't", "just", "only", "first",
                "then", "next", "finally", "salary", "deadline", "meeting", "schedule", "easy",
                "difficult", "good", "bad", "great", "something", "anything", "everything", "about"}
# words that are also ordinary words in some Latin languages
_EN_COLLIDE = {
    "de": {"will", "also", "was", "bin", "die", "hat", "man", "war", "check"},
    "nl": {"also", "then", "will", "check"}, "sv": {"then", "just"}, "da": {"then", "just"},
    "no": {"then", "just"}, "fr": {"point", "simple", "issue", "offer"},
    "es": {"simple"}, "pt": {"simple"}, "it": {"simple"}, "ro": {"simple"},
    "id": {"check"}, "ms": {"check"}, "tl": {"check"},
}

_ALIAS_TO_LANG = {a.lower(): l for l, al in _ALIASES.items() for a in al}
_ALIAS_ALT = "|".join(re.escape(a) for a in sorted(_ALIAS_TO_LANG, key=len, reverse=True))

# whole-answer commands (sticky for the session)
_FULL_CMD = [
    re.compile(r"(?P<l>" + _ALIAS_ALT + r")\s*(?:으로|로)\s*(?:만\s*)?(?:답|대답|답변|말|설명|대화|얘기|이야기|응답)", re.I),
    re.compile(r"(?:answer|respond|reply|speak|talk|explain|write (?:your|the) (?:answer|reply|response)s?)\s+(?:only\s+)?in\s+(?P<l>" + _ALIAS_ALT + r")", re.I),
    re.compile(r"(?:use|switch to)\s+(?P<l>" + _ALIAS_ALT + r")(?:\s+(?:only|from now on|please))?\s*[.!]?$", re.I | re.M),
    re.compile(r"(?P<l>" + _ALIAS_ALT + r")\s*で\s*(?:答え|回答|返答|返事|説明|話|会話)", re.I),
    re.compile(r"(?:用|以|请用|請用)\s*(?P<l>" + _ALIAS_ALT + r")\s*(?:回答|回复|回覆|答复|说明|說明|交流|对话|說|说)", re.I),
]
# partial foreign content: allow the language, keep the answer language
_PART_CMD = [
    re.compile(
        r"(?P<l>" + _ALIAS_ALT + r")\s*(?:으로|로)?\s*[^\n]{0,15}?"
        r"(?:작성|써|쓰|번역|초안|만들|보내|준비"
        r"|(?:표현|예시|문구|메일|원문|그대로)[^\n]{0,12}?(?:알려|보여|써|쓰|작성|만들|넣어|포함|같이|함께|붙여|적어|줘|주세|부탁|추천|제시))",
        re.I,
    ),
    re.compile(r"(?:translate|draft|write|compose|phrase)[^\n]{0,40}?(?:in|into)\s+(?P<l>" + _ALIAS_ALT + r")", re.I),
    re.compile(r"(?P<l>" + _ALIAS_ALT + r")\s*(?:に翻訳|で書いて|の文面|に訳)", re.I),
    re.compile(r"(?:翻译成|翻譯成|译成|写成)\s*(?P<l>" + _ALIAS_ALT + r")", re.I),
]
_ALLOW_ALL_RE = re.compile(r"외국어 허용|allow foreign", re.I)

def _strip_noise(msg):
    msg = strip_technical(_strip_code(_strip_pastes(msg)))
    msg = re.sub(r"https?://\S+|\S+[\\/]\S+", " ", msg)
    return "\n".join(l for l in msg.splitlines() if not l.lstrip().startswith(">"))


def _script_counts(text):
    c = {
        "ko": len(re.findall("[\uAC00-\uD7A3]", text)),
        "ja": len(re.findall("[\u3040-\u30FF]", text)),
        "han": len("".join(_HAN_RUN.findall(text))),
        "latin": len(re.findall(r"[A-Za-z\u00C0-\u024F\u1E00-\u1EFF]", text)),
        "vi": len(re.findall("[ăâđêôơưạảấầẩẫậắằẳẵặẹẻẽếềểễệỉịọỏốồổỗộớờởỡợụủứừửữựỳỵỷỹ]", text, re.I)),
    }
    for s, rx in _SCRIPT_RE.items():
        c[s] = len("".join(rx.findall(text)))
    return c


def _latin_scores(text):
    words = re.findall(r"[a-z\u00E0-\u00FF\u0100-\u024F\u1E00-\u1EFF']+", text.lower())
    if not words:
        return {}
    ws = set(words)
    scores = {l: len(ws & st) for l, st in _STOP.items() if _LANG_SCRIPT[l] == "latin"}
    if len(re.findall("[ăâđêôơưạảấầẩẫậắằẳẵặẹẻẽếềểễệỉịọỏốồổỗộớờởỡợụủứừửữựỳỵỷỹ]", text, re.I)) >= 2:
        scores["vi"] = scores.get("vi", 0) + 3
    return scores


def _latin_lang(text):
    scores = _latin_scores(text)
    if not scores:
        return "en"
    best = max(scores, key=scores.get)
    return best if scores[best] else "en"


def _cyrillic_info(text):
    t = text.lower()
    if re.search("[їєґ]", t):
        return "uk", True, {}
    if re.search("[әғқңұһ]", t):
        return "kk", True, {}
    if re.search("[ђћџљњј]", t):
        return "sr", True, {}
    ws = set(re.findall(r"[\u0400-\u04FF]+", t))
    scores = {l: len(ws & _STOP[l]) for l in ("ru", "bg", "uk", "sr", "kk", "mn")}
    if re.search("[өү]", t):
        return ("kk" if scores["kk"] > scores["mn"] else "mn"), True, scores
    if "і" in t:
        return ("kk" if scores["kk"] > scores["uk"] else "uk"), True, scores
    best = max(scores, key=scores.get)
    return (best if scores[best] else "ru"), False, scores


def _cyrillic_lang(text):
    return _cyrillic_info(text)[0]


def _arabic_lang(text):
    if re.search("[ٹڈڑںےۓ]", text):
        return "ur"
    if re.search("[پچژگکی]", text):
        return "fa"
    return "ar"


def detect_language(text):
    """Best guess of the language a message is written in, or None if too short."""
    t = _strip_noise(text or "")
    c = _script_counts(t)
    others = {s: c[s] for s in _SCRIPT_RANGES}
    top_script = max(others, key=others.get)
    if c["ja"] >= 2 and c["ja"] * 3 >= c["han"]:
        return "ja"
    if c["ko"] >= 2 and c["ko"] >= c["han"] and c["ko"] >= others[top_script]:
        return "ko"
    if c["han"] >= 2 and c["han"] >= others[top_script]:
        return "ja" if c["ja"] else "zh"
    if others[top_script] >= 3 and others[top_script] * 2 >= c["latin"] // 3:
        if top_script == "cyrillic":
            return _cyrillic_lang(t)
        if top_script == "arabic":
            return _arabic_lang(t)
        if top_script == "devanagari":
            if re.search(r"(?<![\u0900-\u097FA-Za-z0-9_])(आहे|आणि|नाही)(?![\u0900-\u097FA-Za-z0-9_])", t): return "mr"
            if re.search(r"(छ|हुन्छ|गर्नु)", t) and not re.search("है", t): return "ne"
            return "hi"
        return _SCRIPT_DEFAULT[top_script]
    if c["latin"] >= 8:
        return _latin_lang(t)
    return None


def _code_lines(lines):
    """Indexes of lines inside fenced or indented code blocks."""
    out, fence = set(), None
    for i, raw in enumerate(lines):
        line = raw[:-1] if raw.endswith("\r") else raw
        if fence is not None:
            out.add(i)
            m = _FENCE_CLOSE_RE.match(line)
            if m and m.group(1)[0] == fence[0] and len(m.group(1)) >= fence[1]:
                fence = None
            continue
        m = _FENCE_OPEN_RE.match(line)
        if m and (m.group(1)[0] == "~" or "`" not in m.group(2)):
            out.add(i)
            fence = (m.group(1)[0], len(m.group(1)))
        elif _INDENT_CODE_RE.match(line):
            out.add(i)
    return out


def _instruction_language(msg):
    """(language, rest) of the user's own sentences: the last real line decides, so a
    pasted foreign block followed by a question in another language works. `rest`
    is the remaining text (pasted / quoted material), used to allow those languages."""
    raw = [l for l in (msg or "").splitlines() if l.strip()]
    skip = technical_lines(raw) | _paste_lines(raw) | _code_lines(raw)
    prose = [i for i, l in enumerate(raw) if i not in skip and not l.lstrip().startswith(">")]
    for idx in reversed(prose[-3:]):
        line = raw[idx]
        lang = detect_language(line)
        if lang:
            return lang, "\n".join(raw[:idx] + raw[idx + 1:])
    return detect_language(msg), ""


# "왜 영어로 대답했지?", "why did you answer in English?": talk about a past reply, not a request
_PAST_AFTER_RE = re.compile(r"\s*(?:했|하였|한\s|한거|한 거|된|되었|하지\s*않|안\s*했)")
# Korean requests: "영어로 대답해", "영어로 답해 줘", "영어로 말하라고", "영어로 답변 부탁해", "영어로만."
_KO_REQUEST_AFTER_RE = re.compile(
    r"(?:변|하)?\s*(?:을|를|은|는|도|만|좀)?\s*"
    r"(?:해|하세요|하십시오|하시오|하라|해라|하자|합시다|할\s*것|하도록|해야|하면|하기\s*바|하길|"
    r"줘|주세요|주십시오|주시|주라|부탁|바랍|바래|요청|[.!]?\s*$)")
_ASK_WHY_RE = re.compile(r"\b(?:why|did you|didn't you|have you|were you)\b|왜|어째서|なぜ|どうして|为什么|為什麼", re.I)
_PART_NEG_KO = re.compile(r"(?:지\s*말|지\s*마|지\s*않|(?<![\uAC00-\uD7A3])안\s*(?:써|쓰|해)|생략|제외|(?<![\uAC00-\uD7A3])빼[줘고서면]|없애|금지|(?<![\uAC00-\uD7A3])말고|섞여|섞이|끼어|들어갔|나왔|나와|나오)")
_PART_PAST_RE = re.compile(r"\s*(?:했|하였|되었|하지\s*않|안\s*했)")
_PART_NEG_EN = re.compile(r"\b(?:don't|do not|never|avoid|without|stop|not)\s+$", re.I)


def _find_cmd(patterns, msg, commands_only=False, partial=False):
    found = []
    msg = msg or ""
    for pat in patterns:
        for m in pat.finditer(msg):
            lang = _ALIAS_TO_LANG.get(m.group("l").lower())
            if not lang:
                continue
            if commands_only or partial:
                a = msg.rfind("\n", 0, m.start()) + 1
                b = msg.find("\n", m.end())
                if b < 0:
                    b = len(msg)
                line = msg[a:b]
                if _ASK_WHY_RE.search(line):
                    continue
                if commands_only and (_PAST_AFTER_RE.match(msg, m.end()) or (pat is patterns[0] and not _KO_REQUEST_AFTER_RE.match(msg, m.end()))):
                    continue   # "영어로 대답하고", "영어로 답하는": a description, not a request
                if partial:
                    if _PART_PAST_RE.match(msg, m.end()):
                        continue
                    if pat is patterns[0] and _PART_NEG_KO.search(msg[m.start():min(b, m.end() + 20)]):
                        continue
                    if pat is patterns[1] and _PART_NEG_EN.search(msg[max(a, m.start() - 20):m.start()]):
                        continue
            found.append((m.start(), lang))
    return [l for _, l in sorted(found)]


def _guard_prefixes():
    texts = list(_GUARDS.values()) + list(_GUARDS_SHORT.values()) + [_GUARD_GENERIC, _GUARD_SHORT_GENERIC]
    return tuple(sorted({t[:t.index("]") + 1] for t in texts if "]" in t[:40]} | {"[pure-language]"}))


# notices the host appends to the user's message ("[System: The skills ... changed ...]")
# A notice may span lines (the skill list), so it may run up to 40 lines; each line is
# scanned with [^\n] only, which keeps the match linear (no backtracking across lines).
_HOST_NOTE_RE = re.compile(r"^[ \t]*\[(?:System|SYSTEM|IMPORTANT|Note|NOTE|Context|CONTEXT)\b"
                           r"(?:[^\n]*\n){0,40}?[^\r\n]*\][ \t]*\r?$", re.M)
_HOST_TURN_RE = re.compile(r"\s*\[(?:System|SYSTEM|IMPORTANT)\s*:")
# one-line wrapper tags ("[OUT-OF-BAND USER MESSAGE — ...]", "[/OUT-OF-BAND USER MESSAGE]")
# Words and separators never overlap and the tail is capped, so matching stays linear.
_HOST_TAG_RE = re.compile(r"^[ \t]*\[/?[A-Z][A-Z0-9]*(?:[ _-][A-Z0-9]+)+\b[^\]\r\n]{0,200}\][ \t]*\r?$", re.M)
# Hermes appends attached files and their warnings below the typed text
# (agent/context_references.py): "--- Attached Context ---" up to the end of the message.
# Those notes are English and come last, so they decided the language instead of the user.
_HOST_FOOTER_RE = re.compile(r"^--- (?:Context Warnings|Attached Context) ---[ \t]*\r?$", re.M)
# Hermes gateways put channel history above the user's message (Discord reply context and
# recent channel messages, Slack threads) and start the message itself with this line
# (gateway/run_inbound.py). The history holds the bot's own notices and other people's
# messages, often in English: they decided the turn's languages instead of the user.
_HOST_CHANNEL_RE = re.compile(r"^\[New message\][ \t]*\r?\n", re.M)
# Claude Code delivers a finished background command as a turn of its own
# ("<task-notification><task-id>…</task-id>…<summary>Background command … completed</summary>…").
# Its ids and English summary decided the language (Czech, then English) mid-session.
# One lazy scan per opening tag, to the closing tag or the end: linear.
_HOST_XML_RE = re.compile(r"<task-notification>[\s\S]*?(?:</task-notification>|\Z)")
# Orca (an agent workspace app) types its own notice into the terminal as a prompt:
# "You have 1 orchestration message. Run `orca orchestration check --run … --terminal …`."
# English and alone in the message, it set the answer language to English mid-session.
_HOST_ORCA_RE = re.compile(r"^[ \t]*You have \d+ orchestration messages?\. Run `orca orchestration [^`\r\n]{0,300}`\.?[ \t]*\r?$", re.M)
# Claude Code wraps pasted text: '<pasted_content id="7bf9">' … '</pasted_content id="7bf9">'.
# Pasted material, like "> " quotes: its languages are allowed, but it is not the user's
# instruction and does not decide the answer language.
_PASTE_OPEN_RE = re.compile(r"<pasted_content\b[^<>\n]{0,100}>")
_PASTE_CLOSE_RE = re.compile(r"</pasted_content\b[^<>\n]{0,100}>")


def _paste_lines(lines):
    """Indexes of the lines inside pasted blocks, tags included (an unclosed paste runs to the end)."""
    out, inside = set(), False
    for i, line in enumerate(lines):
        if not inside and _PASTE_OPEN_RE.search(line):
            inside = True
        if inside:
            out.add(i)
            if _PASTE_CLOSE_RE.search(line):
                inside = False
    return out


def _strip_pastes(msg):
    lines = msg.splitlines()
    pasted = _paste_lines(lines)
    return "\n".join(l for i, l in enumerate(lines) if i not in pasted) if pasted else msg


def own_words(msg):
    """Latin words (lowercase) of the user's own sentences: what stays allowed in later
    turns. Pasted blocks, code blocks, terminal and log lines, quotes, URLs and paths
    are left out: their words are the turn's to quote, not the user's vocabulary.
    Inline code stays (product names are often written as `gufo`)."""
    text = " ".join(_split_code_blocks(_strip_pastes(msg or ""))[::2])
    text = re.sub(r"https?://\S+|\S+[\\/]\S+", " ", strip_technical(text))
    text = "\n".join(l for l in text.splitlines() if not l.lstrip().startswith(">"))
    return list(dict.fromkeys(w.lower() for w in re.findall(r"[A-Za-z]{2,}", text)))


def channel_context(msg):
    """The channel history a gateway put above the user's message ("" when there is none).
    The answer may quote it word for word, but its languages are not the user's."""
    m = _HOST_CHANNEL_RE.search(msg or "")
    return msg[:m.start()] if m else ""


def strip_host_notes(msg):
    """The user's own words: drop host notices, channel history, attachments and this
    plugin's rule lines."""
    msg = msg or ""
    channel = _HOST_CHANNEL_RE.search(msg)
    if channel:
        msg = msg[channel.end():]
    msg = _HOST_ORCA_RE.sub("", _HOST_XML_RE.sub("", msg))
    if not msg.strip() or _HOST_TURN_RE.match(msg):
        return ""   # the whole message is the host's (background job finished, nudges)
    footer = _HOST_FOOTER_RE.search(msg)
    if footer:
        msg = msg[:footer.start()]
    msg = _HOST_TAG_RE.sub("", _HOST_NOTE_RE.sub("", msg))
    prefixes = _guard_prefixes()
    return "\n".join(l for l in msg.splitlines() if not l.lstrip().startswith(prefixes)).strip()


_GUARDS = {
    "ko": _GUARD,
    "en": ("[Output rule] Write this entire answer, including progress notes between tool calls, "
           "in English only. Do not mix Korean, "
           "Chinese or Japanese characters or words into sentences. Proper nouns, acronyms, "
           "code and paths are fine. Put any foreign text that must appear inside backticks "
           "or a code block. Anything else is checked automatically."),
    "ja": ("[出力ルール] この回答はすべて日本語で書くこと。文中に韓国語（ハングル）、"
           "中国語の簡体字、英単語を混ぜないこと。固有名詞・略語・コード・パスは例外。"
           "外国語の原文が必要な場合はバッククォートかコードブロックに入れること。"
           "それ以外の外国文字は自動で検査される。"),
    "zh": ("[输出规则] 本回答必须全部使用中文。句中不要混入韩文、日文假名或英文单词。"
           "专有名词、缩写、代码和路径除外。需要外语原文时请放在反引号或代码块中。"
           "其他外文字符会被自动检查。"),
}
# Short guards: injected every turn and kept in the conversation history, so every
# token here is paid again on each later call. The full guards above are used only
# on the turn after a leak was found.
_GUARDS_SHORT = {
    "ko": ("[출력 규칙] 진행 설명까지 모두 한국어로 쓴다. 외국어 용어는 한국어로 옮기고, "
           "원문이 꼭 필요하면 처음 한 번만 뒤에 괄호와 백틱으로 덧붙인다. 예: 내정 취소(`内定取消し`)"),
    "en": ("[Output rule] Whole reply, progress notes included, in English. Translate foreign terms; "
           "if the original is needed, add it once after the English in parentheses and backticks."),
    "ja": ("[出力ルール] 途中経過も含め全て日本語で書く。外国語の用語は日本語に訳し、"
           "原文が必要なら初出のみ訳語の後に括弧とバッククォートで添える。"),
    "zh": "[输出规则] 包括过程说明在内全部用中文。外文术语要译成中文，必要时仅首次在译文后用括号和反引号附原文。",
}
_GUARD_SHORT_GENERIC = ("[Output rule] Whole reply, progress notes included, in {name}. Translate "
                        "foreign terms; if the original is needed, add it once after the translation in "
                        "parentheses and backticks.")
_ALLOW_SHORT = {"ko": " 허용: {names}.", "ja": " 許可: {names}。", "zh": " 允许: {names}。"}
_GUARD_GENERIC = ("[Output rule] Write this entire answer in {name} only, the language of the "
                  "user's message, including progress notes between tool calls; pasted command output "
                  "in another language does not change it. Do not mix in words or characters from other languages. "
                  "Proper nouns, acronyms, code and paths are fine. Put any foreign text that "
                  "must appear inside backticks or a code block.")
_ALLOW_NOTE = {
    "ko": " 단, 사용자가 요청한 {names} 부분은 허용한다(가능하면 코드 블록 안에 쓴다).",
    "en": " Text in {names} that the user asked for is allowed (prefer a code block).",
    "ja": " ただし、ユーザーが求めた{names}の部分は許可する（できればコードブロックに入れる）。",
    "zh": " 但用户要求的{names}内容可以保留（最好放在代码块中）。",
}



def _user_prose(msg):
    """The user's own prose without host notices, code, paths, or quoted lines."""
    return _strip_noise(strip_host_notes(msg))


def requested_languages(msg):
    """Languages the user explicitly asked to appear (draft in Japanese, translate into
    French). Only these are announced in the guard; languages of pasted material are
    tolerated as quotes but never advertised, or the model takes them as permission."""
    return set(_find_cmd(_PART_CMD, _user_prose(msg), partial=True))


def guard_for(target, allowed, full=False):
    """The rule text injected before the answer. ``full`` (after a leak) is the long,
    explicit version; otherwise a one-line reminder keeps the per-turn cost low."""
    name = LANG_NAMES.get(target, target)
    if full:
        base = _GUARDS.get(target) or _GUARD_GENERIC.format(name=name)
    else:
        base = _GUARDS_SHORT.get(target) or _GUARD_SHORT_GENERIC.format(name=name)
    extra = sorted(allowed - {target})
    if extra:
        if target == "ko":
            names = ", ".join(_KO_NAMES.get(l, l) for l in extra)
        else:
            names = ", ".join(LANG_NAMES.get(l, l) for l in extra)
        notes = _ALLOW_NOTE if full else _ALLOW_SHORT
        base += notes.get(target, _ALLOW_NOTE["en"] if full else " Allowed: {names}.").format(names=names)
    return base


# private-use placeholder put after a leak that stays unfixed; clean() turns it into ⚠ or drops it
_MK = "\uE000"


# ------------------------------------------------- non-Korean target scanning
def _scan_foreign(line, target, allowed, exempt, user_text, res, final, scripts_only=False):
    """Find foreign-script leaks. Leaks are rewritten by the model (final=False)
    or marked (final=True; the original is kept, see ``clean(mark=...)``). scripts_only: Korean target, where Hangul,
    kana, Han and Latin are handled by the dedicated Korean pipeline."""
    ok_scripts = {_LANG_SCRIPT.get(l, "latin") for l in allowed} | {_LANG_SCRIPT.get(target, "latin")}
    spans = []
    if not scripts_only:
        if "hangul" not in ok_scripts:
            spans += [(m.start(), m.end()) for m in _HANGUL_RUN.finditer(line)]
        if "ja" not in ok_scripts:
            spans += [(m.start(), m.end()) for m in _KANA_RUN.finditer(line)]
        if not ({"ja", "han"} & ok_scripts):
            spans += [(m.start(), m.end()) for m in _HAN_RUN.finditer(line)]
        elif "ja" in ok_scripts and "han" not in ok_scripts and _JA_HAN:
            for m in _HAN_RUN.finditer(line):
                for k, ch in enumerate(m.group(0)):
                    if ch not in _JA_HAN:
                        spans.append((m.start() + k, m.start() + k + 1))
    for s, rx in _SCRIPT_RE.items():
        if s not in ok_scripts:
            spans += [(m.start(), m.end()) for m in rx.finditer(line)]
    if not scripts_only:
        if "latin" not in ok_scripts:
            for m in _LATIN_RE.finditer(line):
                w = m.group(1); low = w.lower()
                if w.isupper() or w[0].isupper() or low in _LATIN_ALLOW or low in exempt:
                    continue
                if low in _LATIN_COMMON:
                    spans.append((m.start(), m.end()))
        elif target != "en" and "en" not in allowed and _LANG_SCRIPT.get(target) == "latin":
            bad = _EN_DISTINCT - _STOP.get(target, set()) - _EN_COLLIDE.get(target, set())
            for m in _LATIN_CONTRACTION_RE.finditer(line):
                w = m.group(1); low = w.lower()
                if low in bad and low not in exempt and (w.islower() or w[1:].islower()):
                    spans.append((m.start(), m.end()))
    spans = [s for s in spans if line[s[0]:s[1]] not in user_text]
    if not spans:
        return line
    spans.sort()
    for a, b in spans:
        res.hits.append(("%s-%s" % (target, "mark" if final else "rewrite"), line[a:b],
                         line[max(0, a - 20): b + 20]))
    if not final:
        res.unresolved = True
        return line
    out, pos = [], 0
    for a, b in spans:
        if a < pos:
            continue
        out.append(line[pos:b]); out.append(_MK); pos = b
    out.append(line[pos:])
    return "".join(out)


# ------------------------------------------------------------- Korean helpers
def _jong(ch):
    return (ord(ch) - 0xAC00) % 28 if "\uAC00" <= ch <= "\uD7A3" else 0


def _compose(cho, jung, jong):
    return chr(0xAC00 + (cho * 21 + jung) * 28 + jong)


def _split(ch):
    i = ord(ch) - 0xAC00
    return i // 588, (i % 588) // 28, i % 28


_Y_VOWELS = {2, 6, 7, 12, 17, 20}   # ㅑ ㅕ ㅖ ㅛ ㅠ ㅣ


def _initial_rule(syl):
    """두음법칙 for a word-initial syllable: 녀→여, 력→역, 락→낙."""
    if not ("\uAC00" <= syl <= "\uD7A3"):
        return syl
    cho, jung, jong = _split(syl)
    if cho == 5:                                   # ㄹ
        return _compose(11 if jung in _Y_VOWELS else 2, jung, jong)
    if cho == 2 and jung in _Y_VOWELS:            # ㄴ + y-vowel
        return _compose(11, jung, jong)
    return syl


def _medial_rule(prev, syl):
    """렬/률 after a vowel or ㄴ become 열/율 (비율, 진열)."""
    if syl in ("렬", "률") and prev and (_jong(prev) in (0, 4)):
        return "열" if syl == "렬" else "율"
    return syl


def _read_hanja(run):
    out = []
    for i, ch in enumerate(run):
        r = _READ.get(ch)
        if not r:
            return None
        r = _initial_rule(r) if i == 0 else _medial_rule(out[-1], r)
        out.append(r)
    return "".join(out)


def _fix_particle(repl, rest):
    m = _PARTICLE_RE.match(rest)
    if not m or not repl:
        return rest, 0
    cur = m.group(1)
    with_b, without_b = _PAIR[cur]
    j = _jong(repl[-1])
    want = with_b if j else without_b
    if cur in ("으로", "로") and j == 8:
        want = "로"
    return want, len(cur)


# ------------------------------------------------------------------ cleaning
class _Line:
    __slots__ = ("text", "hits", "unresolved")

    def __init__(self):
        self.text, self.hits, self.unresolved = "", [], False


def _clean_cjk(seg, user_cjk, res, final, convert_punct=True):
    if convert_punct:
        for src, dst in _PUNCT_MAP.items():
            if src in seg:
                seg = seg.replace(src, dst)
    if not _CJK_RE.search(seg):
        return seg
    out, pos = [], 0
    for m in _CJK_RE.finditer(seg):
        if m.start() < pos:
            continue
        run = m.group(0)
        out.append(seg[pos:m.start()])
        pos = m.end()
        if run in user_cjk:
            out.append(run)
            continue
        ctx = seg[max(0, m.start() - 20): m.end() + 20]
        parts, last = [], 0
        for w in _WORD_RE.finditer(run):          # known words first
            res.hits.append(("cjk-word", w.group(0), ctx))
            parts.append((run[last:w.start()], False))
            parts.append((_WORDS[w.group(0)], True))
            last = w.end()
        parts.append((run[last:], False))
        text = ""
        for piece, done in parts:
            if done or not piece:
                text += piece
                continue
            needs_rewrite = (_KANA_RE.search(piece) or any(c in _ZH_FUNC for c in piece)
                             or _read_hanja(piece) is None)
            if needs_rewrite and not final:
                res.unresolved = True
                res.hits.append(("cjk-rewrite", piece, ctx))
                text += piece                    # keep original for the rewrite call
                continue
            reading = _read_hanja(piece)
            if reading and not _KANA_RE.search(piece) and not any(c in _ZH_FUNC for c in piece):
                res.hits.append(("cjk-read", piece, ctx))
                text += reading
            else:
                res.hits.append(("cjk-mark", piece, ctx))
                text += piece + _MK
        if text and text[0] != _MK and "\uAC00" <= text[0] <= "\uD7A3":
            prev = seg[m.start() - 1] if m.start() else ""
            if not _HANGUL_CH.match(prev):        # word start -> 두음법칙 on first syllable
                text = _initial_rule(text[0]) + text[1:]
        out.append(text)
        ptxt, used = _fix_particle(text, seg[pos:])
        if used:
            out.append(ptxt)
            pos += used
    out.append(seg[pos:])
    return "".join(out)


_PHRASE_RE = re.compile(r"(?<![A-Za-z0-9_./\\:@#%=&?+~`-])[a-z]{2,}(?:[ -][a-z]{2,})+(?![A-Za-z0-9_/\\:@#%=&?+~`-]|\.[A-Za-z0-9_])")


_PHRASE_ALLOW = {"pull request", "merge request", "hot reload", "dark mode", "light mode"}


def _english_phrases(seg, exempt):
    """Two or more lowercase English words in a row inside Korean prose."""
    found = []
    for m in _PHRASE_RE.finditer(seg):
        words = re.split(r"[ -]", m.group(0))
        if words[0] in _LATIN_ALLOW or all(w in exempt for w in words):
            continue                              # a command (git push, npm install) or user's words
        if m.group(0) in _PHRASE_ALLOW:
            continue
        if not _HANGUL_CH.search(seg[max(0, m.start() - 30): m.end() + 30]):
            continue
        found.append(m)
    return found


_PROSE_SUFFIX = re.compile(r"(?:ly|tion|sion|ment|ness|ive|ful|ous|able|ible|ity|ance|ence)$")


def _clean_latin(seg, exempt, res, final, glued_only=False):
    phrases = [] if glued_only else _english_phrases(seg, exempt)
    phrase_spans = []
    if phrases:
        for m in phrases:
            res.hits.append(("en-phrase-" + ("mark" if final else "rewrite"), m.group(0),
                             seg[max(0, m.start() - 20): m.end() + 20]))
        if not final:
            res.unresolved = True
            phrase_spans = [(m.start(), m.end()) for m in phrases]
        else:
            out, pos = [], 0
            for k, m in enumerate(phrases):
                out.append(seg[pos:m.end()]); out.append(_MK); pos = m.end()
                phrase_spans.append((m.start() + k, m.end() + k))
            out.append(seg[pos:])
            seg = "".join(out)
    out, pos = [], 0
    for m in _LATIN_RE.finditer(seg):
        if m.start() < pos:
            continue
        if any(pa <= m.start() and m.end() <= pb for pa, pb in phrase_spans):
            continue
        word = m.group(1)
        low = word.lower()
        if word.isupper():
            # All-caps glued straight onto a Korean predicate ending (ECONOM합니다)
            # is a mangled fragment, not an acronym; 4+ letter acronyms + particles/nouns
            # (CORS를, REST로, CASE문) and short caps (CPU를, MVP를, PR합니다) stay exempt.
            if len(word) < 4 or low in _LATIN_ALLOW or low in exempt or not _CAPS_PRED_RE.match(seg[m.end():]):
                continue                          # ACRONYM
        elif word[0].isupper():                   # Proper noun unless a plain common word
            if not word[1:].islower() or low in _PROPER_COLLIDE or low not in _LATIN_COMMON:
                continue
        if low in _LATIN_ALLOW or low in exempt:
            continue
        before = seg[m.start() - 1] if m.start() else ""
        after = seg[m.end()] if m.end() < len(seg) else ""
        glued = bool(_HANGUL_CH.match(before) or _HANGUL_CH.match(after))
        if glued_only and not glued:
            continue                              # English is allowed as a quote
        if not glued and low not in _LATIN_COMMON:
            # an uncommon lowercase word standing alone in a Korean sentence (… legally 다음을 …):
            # only clear prose word shapes, so identifiers (cron, diff, msiexec) cost no rewrite
            if not (word.islower() and len(word) >= 5 and _PROSE_SUFFIX.search(word)
                    and (_HANGUL_CH.search(seg[max(0, m.start() - 12): m.start()])
                         or _HANGUL_CH.search(seg[m.end(): m.end() + 12]))):
                continue
        if not _HANGUL_CH.search(seg[max(0, m.start() - 40): m.end() + 40]):
            continue                              # a genuinely English passage
        ctx = seg[max(0, m.start() - 20): m.end() + 20]
        out.append(seg[pos:m.start()])
        pos = m.end()
        if low in _LATIN_WORDS:
            repl = _LATIN_WORDS[low]
            res.hits.append(("en-fixed", word, ctx))
            rest = seg[pos:]
            ptxt, used = _fix_particle(repl, rest)
            if used:
                out.append(repl + ptxt)
                pos += used
            elif low not in _LATIN_VERB_STEMS and _VERBAL_RE.match(rest):
                out.append(repl + "하")             # check는데 -> 확인하는데
            else:
                out.append(repl)
        elif not final:
            res.unresolved = True
            res.hits.append(("en-rewrite", word, ctx))
            out.append(word)
        else:
            res.hits.append(("en-mark", word, ctx))
            out.append(word + _MK)
    out.append(seg[pos:])
    return "".join(out)


_TARGET_CHARS = {"hangul": "\uAC00-\uD7A3", "ja": "\u3040-\u30FF\u4E00-\u9FFF", "han": "\u4E00-\u9FFF",
                 "latin": "A-Za-z\u00C0-\u024F\u1E00-\u1EFF"}
_TECH_CH = re.compile(r"[\\/:._=<>|*\[\]{}()'\"$#@-]")
_TRIM_CH = " \t\r,.;!?()\"'“”‘’「」"
_QUOTED_RE = re.compile(r'"([^"\n]+)"|(?<![A-Za-z])\'([^\'\n]+)\'|“([^”\n]+)”|‘([^’\n]+)’|「([^」\n]+)」')
_VERBATIM_SEP_RE = re.compile(r"(?:^(?:[-*+>]|\d+[.)])\s+|,\s+|\(\s*|:\s+)")


def _trim_span(line, a, b):
    while a < b and line[a] in _TRIM_CH:
        a += 1
    while b > a and line[b - 1] in _TRIM_CH:
        b -= 1
    return a, b


def _is_verbatim_quote(piece, context):
    if not piece or piece not in context:
        return False
    cjk = bool(_CJK_RE.search(piece) or _HANGUL_RUN.search(piece))
    return (len(piece.split()) >= 3 or len(piece) >= 16 or (cjk and len(piece) >= 10)
            or bool(_TECH_CH.search(piece) and len(piece) >= 6))


def _verbatim_spans(line, target, context):
    """Stretches of ``line`` written in another script that appear word for word in
    ``context`` (the user's message, tool / command output of this turn): quoted
    output, error messages, file names. Short single words never qualify, so a
    leaked word stays caught even when the source material contains it."""
    if not context:
        return []
    script = _LANG_SCRIPT.get(target, "latin")
    chars = _TARGET_CHARS.get(script)
    if chars is None:
        rng = _SCRIPT_RANGES.get(script)
        chars = rng if isinstance(rng, str) else None
    if not chars:
        return []
    spans = []
    for m in re.finditer("[^%s`\n]+" % chars, line):
        ms, me = m.start(), m.end()
        a, b = _trim_span(line, ms, me)
        if _is_verbatim_quote(line[a:b], context):
            spans.append((a, b))
            continue
        found = False
        for q in _QUOTED_RE.finditer(line[ms:me]):
            qa, qb = _trim_span(line, ms + q.start() + 1, ms + q.end() - 1)
            if _is_verbatim_quote(line[qa:qb], context):
                spans.append((qa, qb))
                found = True
        if found:
            continue
        for seg_m in re.finditer(r"[^|—–\n]+", line[a:b]):
            sa, sb = _trim_span(line, a + seg_m.start(), a + seg_m.end())
            if _is_verbatim_quote(line[sa:sb], context):
                spans.append((sa, sb))
                continue
            for k, sep in enumerate(_VERBATIM_SEP_RE.finditer(line[sa:sb])):
                if k >= 12:
                    break
                ta, tb = _trim_span(line, sa + sep.end(), sb)
                if _is_verbatim_quote(line[ta:tb], context):
                    spans.append((ta, tb))
                    break
    return spans


# File paths, URLs and Hermes ``MEDIA:`` lines name real files: one changed character
# (専用 -> 전용, 【 -> [) points the link at a file that does not exist.
_PATH_RE = re.compile(
    r"(?<![A-Za-z0-9_])MEDIA:[^\r\n]*"
    r"|(?<![A-Za-z0-9_])(?:https?|file)://[^\s<>`\"']+"
    r"|(?<![A-Za-z0-9_])[A-Za-z]:[\\/][^\s<>`\"'|*?]*"
    r"|(?<![A-Za-z0-9_\\/])(?:\\\\|~[\\/]|\.\.?[\\/])[^\s<>`\"'|*?]*"
    r"|(?<![A-Za-z0-9_\uAC00-\uD7A3/\\:.])/(?:[^\s/<>`\"']+/)+[^\s<>`\"']*")
_PATH_TAIL = ".,;:!?"
_URL_PARTICLE_RE = re.compile(r"(?<=[A-Za-z0-9_-])(?:에서|으로|로|을|를|은|는|이|가|의|에|와|과|도|만)$")
_MD_LINK_RE = re.compile(r"\[[^\]\n]+\]\(([^\s()]+(?:\([^\s()]*\)[^\s()]*)*)\)")


def path_spans(line):
    """(start, end) of file paths, URLs and ``MEDIA:`` directives in ``line``; sentence
    punctuation and an unmatched closing parenthesis after a path are not part of it."""
    out = []
    for m in _PATH_RE.finditer(line):
        a, b = m.start(), m.end()
        if not line.startswith("MEDIA:", a):
            while b > a and (line[b - 1] in _PATH_TAIL or
                             (line[b - 1] == ")" and line.count("(", a, b) < line.count(")", a, b))):
                b -= 1
            if line.startswith(("http://", "https://", "file://"), a):
                m_ko = _URL_PARTICLE_RE.search(line[a:b])
                if m_ko:
                    b -= len(m_ko.group(0))
        if b - a >= 3:
            out.append((a, b))
    return out


def _md_link_dests(line):
    """(start, end) of relative or absolute Markdown link destinations in ``line``."""
    out = []
    for m in _MD_LINK_RE.finditer(line):
        if re.search(r"[/\\.#:]", m.group(1)):
            out.append((m.start(1), m.end(1)))
    return out


def _merge_spans(spans):
    out = []
    for a, b in sorted(spans):
        if out and a < out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], b))
        else:
            out.append((a, b))
    return out


def _clean_line(line, exempt, user_cjk, final=False, target="ko", allowed=frozenset(), user_text="",
                context=""):
    codes = [(m.start(), m.end()) for m in _INLINE_CODE.finditer(line)]
    paths = path_spans(line)
    links = _md_link_dests(line)
    spans = _merge_spans(codes + _verbatim_spans(line, target, context) + paths + links)
    if not spans:
        return _clean_line_raw(line, exempt, user_cjk, final, target, allowed, user_text)
    keep, masked, pos = [], [], 0
    for k, (a, b) in enumerate(spans):
        # paths, links and inline code keep their length, so the Hangul-distance check reads the line as before
        keep_len = any(p < b and q > a for p, q in (*paths, *links, *codes))
        ph = chr(0xE100 + k) * ((b - a) if keep_len else 1)
        masked.append(line[pos:a]); masked.append(ph); keep.append((ph, line[a:b])); pos = b
    masked.append(line[pos:])
    res = _clean_line_raw("".join(masked), exempt, user_cjk, final, target, allowed, user_text)
    for ph, piece in keep:
        res.text = res.text.replace(ph, piece)
    return res


_GLOSS_RE = re.compile("([\u3040-\u30FF\u3400-\u9FFF\uF900-\uFAFF]+)\\(([\uAC00-\uD7A3][\uAC00-\uD7A3 ·]*)\\)")


def _fix_gloss(line, quote_ok, res=None):
    """``内定(내정)``: the Korean gloss is already there. Keep it as the word and the
    original only as a quote when quoting is allowed: 내정(`内定`), else 내정."""
    def repl(m):
        if res is not None:
            res.hits.append(("cjk-gloss", m.group(1), line[max(0, m.start() - 20): m.end() + 20]))
        return "%s(`%s`)" % (m.group(2), m.group(1)) if quote_ok else m.group(2)
    return _GLOSS_RE.sub(repl, line)


def _glued(text, m):
    before = text[m.start() - 1] if m.start() else ""
    after = text[m.end()] if m.end() < len(text) else ""
    return bool(_HANGUL_CH.match(before) or _HANGUL_CH.match(after))


def _masked(text, rx, pick, fn):
    """Run ``fn`` on ``text`` with the ``rx`` matches that ``pick`` rejects hidden."""
    keep = []

    def hide(m):
        if pick(m):
            return m.group(0)
        keep.append(m.group(0))
        return chr(0xF0000 + len(keep) - 1)
    out = fn(rx.sub(hide, text))
    for k, piece in enumerate(keep):
        out = out.replace(chr(0xF0000 + k), piece)
    return out


def _clean_line_raw(line, exempt, user_cjk, final=False, target="ko", allowed=frozenset(), user_text=""):
    res = _Line()
    if target != "ko":
        res.text = _scan_foreign(line, target, allowed, exempt, user_text, res, final)
        return res
    t = _fix_gloss(line, quote_ok=bool({"ja", "zh"} & allowed), res=res)
    if not ({"ja", "zh"} & allowed):
        t = _clean_cjk(t, user_cjk, res, final)
    else:
        # Another language may be quoted, but not woven into a Korean sentence:
        # a run glued to Hangul (日本の中途採用에서는) or Chinese grammar when only
        # Japanese is allowed (취소理由是) is still a leak.
        t = _masked(t, _CJK_RE, lambda m: _glued(t, m) or ("zh" not in allowed and
                                                            any(c in _ZH_FUNC for c in m.group(0))),
                    lambda x: _clean_cjk(x, user_cjk, res, final, convert_punct=False))
    t = _clean_latin(t, exempt, res, final, glued_only="en" in allowed)
    if not res.unresolved or final:
        t = _scan_foreign(t, target, allowed, exempt, user_text, res, final, scripts_only=True)
    else:
        _scan_foreign(t, target, allowed, exempt, user_text, res, final, scripts_only=True)
    res.text = t
    return res


MARK_OPEN, MARK_CLOSE = "⟦", "⟧"   # ⟦ ⟧ around the leaked words of a second try


def rewrite_instructions(target, allowed, sample, lines=()):
    """``lines``: the lines being sent; a line with ⟦marked⟧ words (the second try of a
    line the model returned unchanged) adds the rule for the marks."""
    name = LANG_NAMES.get(target, target)
    text = ("Each line mixes in words from other languages. Rewrite each line entirely in natural "
            "%s, translating every foreign word; same meaning. " % name)
    if sample and target not in LANG_NAMES:
        text += "Target language = language of: %s. " % sample[:120]
    keep = sorted(allowed - {target})
    if keep:
        text += "Keep %s text as is. " % ", ".join(LANG_NAMES.get(l, l) for l in keep)
    if any(MARK_OPEN in l for l in lines):
        text += ("Words in %s%s are foreign: replace each with %s words of the same meaning "
                 "(never just delete it) and drop the marks. " % (MARK_OPEN, MARK_CLOSE, name))
    text += ("Keep markdown, numbers, `code`, URLs, paths, names, ACRONYMS. "
             "Same line count and order, no numbering.")
    return text


def _mark_words(line, words):
    """``line`` with each of ``words`` wrapped in ⟦ ⟧ (longest first, one pass)."""
    words = sorted(set(words), key=lambda w: (-len(w), w))
    return re.sub("|".join(re.escape(w) for w in words), lambda m: MARK_OPEN + m.group(0) + MARK_CLOSE, line)


def rewrite_max_tokens(lines):
    """Output budget for a rewrite: roughly the input size plus headroom."""
    return 64 + sum(len(l) for l in lines) * 2


REWRITE_SCHEMA = {"type": "object", "additionalProperties": False, "required": ["lines"],
                  "properties": {"lines": {"type": "array", "items": {"type": "string"}}}}


def number_lines(lines):
    return "\n".join("%d\t%s" % (i + 1, l) for i, l in enumerate(lines))


def parse_rewrite(parsed, n):
    """Validate a structured rewrite answer; returns n strings or None."""
    if not isinstance(parsed, dict) or not isinstance(parsed.get("lines"), list):
        return None
    got = [re.sub(r"^\d+\t", "", str(x)) for x in parsed["lines"]]
    return got if len(got) == n else None


_PREFIX_RE = re.compile(r"^\s*(?:[-*+]|\d+[.)]|#{1,6}|>|\|)?\s*")


def _structure_ok(orig, new):
    """A rewrite must keep the line's markdown skeleton: list/heading prefix,
    table pipes, inline code, links and URLs, and must not explode in length."""
    if not isinstance(new, str) or not new.strip():
        return False
    if "\n" in new.strip():
        return False
    if _PREFIX_RE.match(orig).group(0).strip() != _PREFIX_RE.match(new).group(0).strip():
        return False
    if orig.count("|") != new.count("|"):
        return False
    if any(tok not in new for tok in _INLINE_CODE.findall(orig)):
        return False
    if any(orig[a:b] not in new for a, b in path_spans(orig)):
        return False
    if any(("](%s)" % orig[a:b]) not in new for a, b in _md_link_dests(orig)):
        return False
    return len(new) <= max(40, len(orig) * 3)


def _prose_indexes(lines):
    """Indexes of lines outside fenced code blocks that are not terminal / log lines."""
    stripped = [l[:-1] if l.endswith("\r") else l for l in lines]
    out, fence = [], None
    tech = technical_lines(stripped)
    for i, line in enumerate(stripped):
        if fence is not None:
            m = _FENCE_CLOSE_RE.match(line)
            if m and m.group(1)[0] == fence[0] and len(m.group(1)) >= fence[1]:
                fence = None
            continue
        m = _FENCE_OPEN_RE.match(line)
        if m and (m.group(1)[0] == "~" or "`" not in m.group(2)):
            fence = (m.group(1)[0], len(m.group(1)))
            continue
        if i not in tech:
            out.append(i)
    return out


def _target_chars(target):
    script = _LANG_SCRIPT.get(target, "latin")
    chars = _TARGET_CHARS.get(script)
    if chars is None:
        rng = _SCRIPT_RANGES.get(script)
        chars = rng if isinstance(rng, str) else ""
    return chars


def _letters(text):
    return [c for c in text if c.isalpha()]


def wrong_language(text, target, allowed=frozenset(), min_letters=40):
    """The language a whole answer is written in when it is not the target (an
    English answer to a Korean conversation, French vs English, Chinese vs Japanese),
    else None. Code, URLs, paths and terminal output are ignored."""
    lines = (text or "").split("\n")
    prose = "\n".join(_INLINE_CODE.sub(" ", lines[i][:-1] if lines[i].endswith("\r") else lines[i]) for i in _prose_indexes(lines))
    prose = re.sub(r"https?://\S+|\S+[\\/]\S+", " ", prose)
    letters = _letters(prose)
    if len(letters) < min_letters:
        return None
    lang = detect_language(prose)
    if not lang or lang == target or lang in allowed:
        return None
    s_lang = _LANG_SCRIPT.get(lang, "latin")
    s_target = _LANG_SCRIPT.get(target, "latin")
    need = 2 if min_letters < 30 else 3
    if target == "ja" and lang == "zh":
        return None if len(_KANA_RE.findall(prose)) * 100 >= len(letters) * 5 else "zh"
    if s_lang != s_target:
        chars = _target_chars(target)
        if not chars:
            return None
        own = len(re.findall("[%s]" % chars, prose))
        if own * 100 >= len(letters) * 15:          # mostly mixed, not wholly foreign
            return None
        return lang
    if s_target == "latin":
        scores = _latin_scores(prose)
        return lang if scores.get(lang, 0) >= need and scores.get(lang, 0) >= scores.get(target, 0) * 2 + 1 else None
    if s_target == "cyrillic":
        _, distinct, scores = _cyrillic_info(prose)
        if distinct:
            return lang
        return lang if scores.get(lang, 0) >= need and scores.get(lang, 0) >= scores.get(target, 0) * 2 + 1 else None
    if s_target in ("arabic", "devanagari"):
        if lang not in ("ar", "hi"):
            return lang
        return lang if len(letters) >= max(60, min_letters) else None
    return None


def _whole_lines(lines, target, lang=""):
    """Indexes of the prose lines a whole-answer rewrite sends (mirrors wholeLines in js/engine.mjs)."""
    chars = _target_chars(target)
    same_script = (_LANG_SCRIPT.get(lang) == _LANG_SCRIPT.get(target)) or (target == "ja" and lang == "zh")
    idxs = []
    for i in _prose_indexes(lines):
        raw_line = lines[i][:-1] if lines[i].endswith("\r") else lines[i]
        body = _INLINE_CODE.sub(" ", raw_line)
        lets = _letters(body)
        if not same_script:
            if len([c for c in lets if not re.match("[%s]" % chars, c)]) >= 3:
                idxs.append(i)
        elif target == "ja" and lang == "zh":
            if len(lets) >= 3 and len(_KANA_RE.findall(body)) * 10 < len(lets):
                idxs.append(i)
        elif len(lets) >= 3:
            idxs.append(i)
    return idxs


def _whole_rewrite(text, target, allowed, user_text, rewriter, lang, hits, limit=80):
    lines = text.split("\n")
    chars = _target_chars(target)
    same_script = (_LANG_SCRIPT.get(lang) == _LANG_SCRIPT.get(target)) or (target == "ja" and lang == "zh")
    idxs = _whole_lines(lines, target, lang)
    if not idxs:
        return text
    first_orig = lines[idxs[0]][:-1] if lines[idxs[0]].endswith("\r") else lines[idxs[0]]
    hits.append(("whole-%s" % ("rewrite" if rewriter else "mark"), lang, first_orig.strip()[:60]))
    if rewriter is None:
        return text
    idxs = idxs[:limit]
    orig_bodies = [lines[i][:-1] if lines[i].endswith("\r") else lines[i] for i in idxs]
    try:
        got = rewriter(orig_bodies, target, allowed, user_text) or []
    except Exception as exc:  # the answer must never be lost
        log.warning("pure-language: whole-answer rewrite failed: %s", exc)
        return text
    for i, orig_body, g in zip(idxs, orig_bodies, got):
        if not (g and g.strip() and _structure_ok(orig_body, g)):
            continue
        if not same_script:
            ok = bool(re.search("[%s]" % chars, g))
        elif target == "ja" and lang == "zh":
            ok = g.strip() != orig_body.strip() and (bool(_KANA_RE.search(g)) or not wrong_language(g, target, allowed, min_letters=12))
        else:
            ok = g.strip() != orig_body.strip() and not wrong_language(g, target, allowed, min_letters=12)
        if ok:
            cr = "\r" if lines[i].endswith("\r") else ""
            hits.append(("rewritten", orig_body.strip()[:60], g.strip()[:60]))
            lines[i] = g + cr
    return "\n".join(lines)


def _sentences(line):
    """(start, end) of sentences in a line: split after sentence punctuation
    outside inline code."""
    codes = [(m.start(), m.end()) for m in _INLINE_CODE.finditer(line)]
    out, start, ci = [], 0, 0
    n = len(line)
    for k, ch in enumerate(line):
        while ci < len(codes) and codes[ci][1] <= k:
            ci += 1
        if ci < len(codes) and codes[ci][0] <= k < codes[ci][1]:
            continue
        if ch in ".!?" and k + 1 < n and line[k + 1] == " ":
            end = k + 1
            while end < n and line[end] == " ":
                end += 1
            out.append((start, k + 1))
            start = end
        elif ch in "。！？" and k + 1 < n and line[k + 1] not in "」』”）)]\"'":
            end = k + 1
            while end < n and line[end] == " ":
                end += 1
            out.append((start, k + 1))
            start = end
    if start < n:
        out.append((start, n))
    return out


def _cache_has(key):
    with _CACHE_LOCK:
        return key in _REWRITE_CACHE


def _cache_get(key):
    with _CACHE_LOCK:
        return _REWRITE_CACHE.get(key)


def _cache_put(key, value):
    with _CACHE_LOCK:
        if key not in _REWRITE_CACHE and len(_REWRITE_CACHE) >= _CACHE_MAX:
            _REWRITE_CACHE.pop(next(iter(_REWRITE_CACHE)), None)
        _REWRITE_CACHE[key] = value


def clean(text, user_words=(), user_cjk=(), rewrite=True, target="ko", allowed=frozenset(), user_text="",
          rewriter=None, max_lines=20, context="", local_first=False, mark=False, retry_within=3.0):
    """Returns (cleaned_text, hits). Pure apart from the optional rewrite call.

    With a rewriter, every line that leaks is rewritten by the model: word tables and
    Hanja readings can read awkwardly (Japanese ``書類選考`` read as 서류선고), so they
    are only the fallback when the rewrite fails. ``local_first=True`` restores the
    old order (rules first, the model only for what they cannot fix).

    ``mark``: put ⚠ after what neither the model nor the rules could fix (default: leave
    it as written).

    ``retry_within``: a line the model returned unchanged (or still leaking) is sent once
    more with its leaked words marked, when the first call answered within this many seconds.

    ``context``: other material of this turn the answer may quote word for word
    (tool and command output). Terminal, log and stack-trace lines are never touched."""
    allowed = frozenset(allowed)
    pre_hits = []
    lang = wrong_language(text, target, allowed)
    if lang:                                  # the whole answer is in another language
        text = _whole_rewrite(text, target, allowed, user_text, rewriter if rewrite else None,
                              lang, pre_hits, limit=max(60, int(max_lines)))
        return text, pre_hits                 # never sprinkle marks over an untranslated answer
    context = (user_text or "") + "\n" + (context or "")
    parts = _split_code_blocks(text)
    code_terms = {
        w.lower()
        for c in [*parts[1::2], *(m.group(0) for p in parts[::2] for m in _INLINE_CODE.finditer(p))]
        for w in re.findall(r"[A-Za-z]{2,}", c)
    }
    exempt = set(user_words) | code_terms
    user_cjk = set(user_cjk)
    kw = dict(target=target, allowed=allowed, user_text=user_text, context=context)
    model_all = bool(rewrite and rewriter is not None and not local_first)

    def foreign(s):
        # A sentence wholly in another language inside an answer in the target: its words
        # are not leaks one by one (that is how quotes and names look), so it was never
        # sent, and a drifted sentence stayed as written. Material of this turn (tool
        # output, the user's message) quoted word for word is left alone.
        s = s.strip()
        return bool(s) and s not in context and wrong_language(s, target, allowed, min_letters=12) is not None

    def foreign_in_line(s):
        if foreign(s):
            return True
        if len(s) > 80 and not s.lstrip().startswith("|"):
            return any(foreign(s[a:b]) for a, b in _sentences(s))
        return False

    base_needs = (lambda r: r.unresolved or any(h[0] != "cjk-gloss" for h in r.hits)) if model_all else (lambda r: r.unresolved)
    needs = (lambda r, s="": base_needs(r) or foreign_in_line(s)) if model_all else (lambda r, s="": base_needs(r))
    hits, pending, split_parts = pre_hits, [], {}
    for i in range(0, len(parts), 2):
        lines = parts[i].split("\n")
        bodies = [l[:-1] if l.endswith("\r") else l for l in lines]
        tech = technical_lines(bodies)
        for j, line in enumerate(lines):
            if j in tech:
                continue                          # pasted prompt / output / trace line
            cr = "\r" if line.endswith("\r") else ""
            body = line[:-1] if cr else line
            r = _clean_line(body, exempt, user_cjk, final=not rewrite, **kw)
            hits.extend(r.hits)
            if needs(r, body):
                pending.append((i, j, body, cr))
            lines[j] = r.text + cr
        split_parts[i] = lines
    if pending:
        ck = lambda o: (target, tuple(sorted(allowed)), o)
        # Long lines: send only the sentences that leak, so the model writes (and bills)
        # far fewer output tokens than the whole paragraph.
        plans = []                                 # per pending line: [(start, end)] units
        for _, _, orig, _ in pending:
            units = []
            if len(orig) > 80 and not orig.lstrip().startswith("|"):
                for a, b in _sentences(orig):
                    if needs(_clean_line(orig[a:b], exempt, user_cjk, final=False, **kw), orig[a:b]):
                        units.append((a, b))
            plans.append(units or [(0, len(orig))])
        todo = [orig[a:b] for (_, _, orig, _), units in zip(pending, plans) for a, b in units]
        todo = [u for u in dict.fromkeys(todo) if not _cache_has(ck(u))][:max(1, int(max_lines))]
        answered = rewrite and rewriter is not None   # the model answered: a second try may help
        elapsed = 0.0
        if todo and answered:
            got = []
            started = time.monotonic()
            try:
                got = rewriter(todo, target, allowed, user_text) or []
            except Exception as exc:  # the answer must never be lost
                log.warning("pure-language: rewriter failed: %s", exc)
            elapsed = time.monotonic() - started
            answered = bool(got)
            for o, g in zip(todo, got):
                if _structure_ok(o, g):
                    _cache_put(ck(o), g)

        def accepted(o, whole):
            g = _cache_get(ck(o))
            g = (g if whole else (g or "").strip()) if g and g.strip() else None
            if g is not None and g != o and not any(
                    h[0].endswith("mark") for h in _clean_line(g, exempt, user_cjk, final=True, **kw).hits) \
                    and not (model_all and half(g)):    # half translated: a sentence still another language
                return g
            return None

        def half(g):
            return any(foreign(g[a:b]) for a, b in _sentences(g))

        # A small model often returns a short line unchanged ("안 Suchように" came back as sent,
        # alone, every time). Send those once more with the leaked words marked, which it does
        # translate. Only after a quick answer: the second call must fit the host's hook limit.
        if answered and elapsed <= retry_within:
            again = {}
            for (_, _, orig, _), units in zip(pending, plans):
                for a, b in units:
                    o = orig[a:b]
                    if o in again or accepted(o, (a, b) == (0, len(orig))) is not None:
                        continue
                    left = [h[1] for h in _clean_line(o, exempt, user_cjk, final=True, **kw).hits
                            if h[0].endswith("mark") and h[1] and h[1] in o]
                    if model_all and foreign(o):
                        left = [o.strip()]            # a sentence in another language: all of it
                    if left and MARK_OPEN not in o and MARK_CLOSE not in o:
                        m = _mark_words(o, left)
                        if not _cache_has(ck(m)):   # tried before: do not ask again
                            again[o] = m
            again = dict(list(again.items())[:max(1, int(max_lines))])
            if again:
                got = []
                try:
                    got = rewriter(list(again.values()), target, allowed, user_text) or []
                except Exception as exc:  # the answer must never be lost
                    log.warning("pure-language: rewriter failed on the second try: %s", exc)
                for (o, m), g in zip(again.items(), got):
                    if isinstance(g, str):
                        _cache_put(ck(m), g)
                    if (isinstance(g, str) and MARK_OPEN not in g and MARK_CLOSE not in g
                            and _structure_ok(o, g)):
                        _cache_put(ck(o), g)
        for (i, j, orig, cr), units in zip(pending, plans):
            cand, pos, used = [], 0, 0
            for a, b in units:                    # apply each verified unit; keep the rest
                g = accepted(orig[a:b], (a, b) == (0, len(orig)))
                cand.append(orig[pos:a])
                if g is not None:
                    cand.append(g)
                    used += 1
                else:
                    cand.append(orig[a:b])
                pos = b
            cand.append(orig[pos:])
            fixed = _clean_line("".join(cand), exempt, user_cjk, final=True, **kw)   # rules + marks for leftovers
            if used:
                hits.append(("rewritten", orig.strip()[:60], fixed.text.strip()[:60]))
            hits.extend(h for h in fixed.hits if h[0].endswith(("mark", "read")))
            split_parts[i][j] = fixed.text + cr
    for i, lines in split_parts.items():
        parts[i] = "\n".join(lines)
    # what neither the model nor the rules could fix: left as written, or flagged with ⚠
    return "".join(parts).replace(_MK, "⚠" if mark else ""), hits


# ------------------------------------------------------------------ logging
_LOG_MAX = 1_000_000


def write_log(path, session_id, hits):
    """Append hit snippets (never whole answers); rotate at 1 MB."""
    if not path or not hits:
        return
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        if os.path.exists(path) and os.path.getsize(path) > _LOG_MAX:
            os.replace(path, path + ".1")
        with open(path, "a", encoding="utf-8") as fh:
            stamp = time.strftime("%Y-%m-%d %H:%M:%S")
            for h in hits:
                kind, word, ctx = (list(h) + ["", "", ""])[:3]
                fh.write("%s\t%s\t%s\t%s\t%s\n" % (stamp, session_id, kind, word,
                                                   str(ctx).replace("\n", " ").replace("\t", " ")))
    except OSError as exc:
        log.warning("pure-language: log write failed: %s", exc)


def foreign_sentence_hits(text, target="ko", allowed=frozenset(), user_text="", context=""):
    """Sentences wholly in another language inside a reply in the target (not quoted from context)."""
    allowed = frozenset(allowed or ())
    if wrong_language(text, target, allowed):
        return []
    full_ctx = (user_text or "") + "\n" + (context or "")

    def is_foreign(s):
        s = s.strip()
        return bool(s) and s not in full_ctx and wrong_language(s, target, allowed, min_letters=12) is not None

    hits = []
    parts = _split_code_blocks(text or "")
    for i in range(0, len(parts), 2):
        lines = parts[i].split("\n")
        bodies = [l[:-1] if l.endswith("\r") else l for l in lines]
        tech = technical_lines(bodies)
        for j, body in enumerate(bodies):
            if j in tech or not body.strip():
                continue
            if is_foreign(body):
                hits.append(("foreign-rewrite", body.strip()[:60], body.strip()[:60]))
            elif len(body) > 80 and not body.lstrip().startswith("|"):
                for a, b in _sentences(body):
                    sent = body[a:b]
                    if is_foreign(sent):
                        hits.append(("foreign-rewrite", sent.strip()[:60], body.strip()[:60]))
    return hits


def has_foreign_sentence(text, target="ko", allowed=frozenset(), user_text="", context=""):
    """True when ``text`` contains a prose line or sentence wholly in another language."""
    return bool(foreign_sentence_hits(text, target=target, allowed=allowed, user_text=user_text, context=context))


def leaks(text, user_words=(), user_cjk=(), target="ko", allowed=frozenset(), user_text="", context=""):
    """Hits for a finished answer without rewriting anything (CLI adapters)."""
    _, hits = clean(text, user_words, user_cjk, rewrite=False, target=target,
                    allowed=allowed or frozenset({target}), user_text=user_text, context=context)
    return [h for h in hits if h[0] != "rewritten"]


_ONCE_RE = re.compile(r"이번(?:만|에는|엔)|이 질문(?:만|에는|은)|just (?:this|once)|this time|今回(?:だけ)?|这次|這次", re.I)


def resolve_turn(memo, session_id, msg, default="en"):
    """Decide (target, allowed, skip) for this turn. ``memo`` is a dict the caller keeps
    between turns (in memory or on disk); sticky and last-used languages live in it."""
    key = session_id or "default"
    _sticky = memo.setdefault("sticky", {})
    _last = memo.setdefault("last", {})
    msg = strip_host_notes(msg)
    prose = _strip_noise(msg)
    full = _find_cmd(_FULL_CMD, prose, commands_only=True)
    once = bool(full) and bool(_ONCE_RE.search(prose))
    if full and not once:
        _sticky[key] = full[-1]
    part = set(_find_cmd(_PART_CMD, prose, partial=True))
    inst, rest = _instruction_language(msg)
    if inst and inst != (_last.get(key) or default) and _LANG_SCRIPT.get(inst) == "latin" and _short_latin(prose):
        inst = None   # "continue", "ok", "go on": a short English word does not switch the language
    if full:
        target = full[-1]
    else:
        target = _sticky.get(key) or inst or _last.get(key) or default
    if not once:
        _last[key] = target
    allowed = {target} | part
    # languages of pasted / quoted material are allowed (quoting, translating)
    t = strip_technical(_strip_code(rest))
    t = re.sub(r"https?://\S+|\S+[\\/]\S+", " ", t)
    c = _script_counts(t)
    if c["ko"] >= 6: allowed.add("ko")
    if c["ja"] >= 3: allowed.add("ja")
    if c["han"] >= 6 and not c["ja"]: allowed.add("zh")
    for s in _SCRIPT_RANGES:
        if c[s] >= 6:
            allowed.add(detect_language(t) if _LANG_SCRIPT.get(detect_language(t) or "") == s else _SCRIPT_DEFAULT[s])
    if len(re.findall(r"[A-Za-z]{2,}", t)) >= 8:
        allowed.add(_latin_lang(t))
    skip = bool(_ALLOW_ALL_RE.search(msg))
    for d in (_sticky, _last):
        if len(d) > 200:
            for k in list(d)[:-100]:
                d.pop(k, None)
    return target, frozenset(allowed), skip


def _short_latin(text):
    words = re.findall(r"[A-Za-z\u00C0-\u024F\u1E00-\u1EFF']+", text or "")
    return len(words) <= 3 and sum(len(w) for w in words) < 25


# Said right after a progress note (the text between tool calls) came out in another language.
_NOTE_FEEDBACK = {
    "ko": "[출력 규칙] 방금 쓴 진행 설명이 한국어가 아니었다. 다음 진행 설명과 답변은 모두 한국어로 쓴다. "
          "이 대화의 앞선 진행 설명이 다른 언어였어도 따라 하지 않는다.",
    "en": "[Output rule] Your last progress note was not in English. Write every following note and the answer "
          "in English, even if earlier notes in this conversation were not.",
    "ja": "[出力ルール] 直前の進捗メモが日本語ではなかった。以降の進捗メモと回答はすべて日本語で書く。"
          "この会話の以前のメモが他の言語でも真似しない。",
    "zh": "[输出规则] 刚才的进度说明不是中文。之后的进度说明和回答全部用中文写，即使本对话之前的说明用了其他语言也不要模仿。",
}


# Said at the start of a turn whose earlier turns had progress notes in another language.
_NOTE_FEEDBACK_EARLIER = {
    "ko": "[출력 규칙] 이 대화의 앞선 진행 설명 중 한국어가 아닌 것이 있었다. 그것을 따라 하지 말고 "
          "이번 진행 설명과 답변은 모두 한국어로 쓴다.",
    "en": "[Output rule] Some earlier progress notes in this conversation were not in English. Do not copy "
          "them; write every note and the answer of this turn in English.",
    "ja": "[出力ルール] この会話の以前の進捗メモに日本語でないものがあった。真似せず、"
          "今回の進捗メモと回答はすべて日本語で書く。",
    "zh": "[输出规则] 本对话之前的进度说明有些不是中文。不要模仿，本轮的进度说明和回答全部用中文写。",
}


# Said once when a session starts (Claude Code SessionStart): the moments a reply drifts into
# another language, named before they happen instead of corrected after.
_SESSION_NOTE = {
    "ko": "[출력 규칙] 이 세션의 답변 언어는 한국어다. 진행 설명과 답변을 모두 한국어로 쓴다. 특히 다음 순간에도 "
          "바꾸지 않는다: 다른 언어로 된 도구 출력·로그·문서·코드를 읽은 직후, 다른 언어로 코드·주석·커밋 메시지를 "
          "쓴 직후, 하위 에이전트가 다른 언어로 결과를 돌려준 직후, 이 대화의 앞선 메시지가 다른 언어였을 때. "
          "저장소에 남기는 결과물은 그 저장소의 관례를 따르되, 사용자에게 하는 말은 그 직후에도 한국어로 쓴다.",
    "ja": "[出力ルール] このセッションの回答言語は日本語。途中経過も回答もすべて日本語で書く。特に次の場面でも変えない: "
          "他の言語のツール出力・ログ・文書・コードを読んだ直後、他の言語でコード・コメント・コミットメッセージを書いた直後、"
          "サブエージェントが他の言語で結果を返した直後、この会話の以前のメッセージが他の言語だったとき。"
          "リポジトリに残す成果物はそのリポジトリの慣例に従うが、ユーザーへの言葉はその直後も日本語で書く。",
    "zh": "[输出规则] 本会话的回答语言是中文。过程说明和回答全部用中文写。以下时刻也不要改变：读完其他语言的工具输出、日志、"
          "文档或代码之后，用其他语言写完代码、注释或提交信息之后，子代理用其他语言返回结果之后，本对话之前的消息是其他语言时。"
          "留在仓库里的成果遵循该仓库的惯例，但对用户说的话在那之后也用中文写。",
}
_SESSION_NOTE_GENERIC = (
    "[Output rule] The answer language of this session is {name}. Write every progress note and the answer in "
    "{name}. Keep to it in particular right after reading tool output, logs, documents or code in another "
    "language, right after writing code, comments or commit messages in another language, right after a "
    "subagent reports in another language, and when earlier messages in this conversation were in another "
    "language. Files left in a repository follow that repository's conventions; what you say to the user "
    "right after is still in {name}.")
_SESSION_NOTE_UNKNOWN = (
    "[Output rule] Each user message in this session is followed by an [Output rule] line naming the answer "
    "language. Keep to it in every progress note between tool calls as well as in the answer, in particular "
    "right after reading tool output, logs, documents or code in another language, right after writing code, "
    "comments or commit messages in another language, right after a subagent reports in another language, and "
    "when earlier messages in this conversation were in another language.")


def session_note(target=None):
    """The rule said once when a session starts. ``target``: the session's language when it
    is known (a resumed session, or a default_language set by the user); None when it is not."""
    if not target:
        return _SESSION_NOTE_UNKNOWN
    if target in _SESSION_NOTE:
        return _SESSION_NOTE[target]
    return _SESSION_NOTE_GENERIC.format(name=LANG_NAMES.get(target, target))


def note_feedback(target, earlier=False):
    """The correction added after a progress note written in the wrong language
    (``earlier``: the notes of earlier turns, said once at the start of a turn)."""
    table = _NOTE_FEEDBACK_EARLIER if earlier else _NOTE_FEEDBACK
    if target in table:
        return table[target]
    name = LANG_NAMES.get(target, target)
    if earlier:
        return (f"[Output rule] Some earlier progress notes in this conversation were not in {name}. Do not "
                f"copy them; write every note and the answer of this turn in {name}.")
    return (f"[Output rule] Your last progress note was not in {name}. Write every following note and the "
            f"answer in {name}, even if earlier notes in this conversation were not.")


def note_off_language(text, target, allowed=frozenset()):
    """A progress note (short text before a tool call) written in another language."""
    return wrong_language(text, target, allowed, min_letters=12)


# ------------------------------------------------------------ artifact check
_HANGUL_SYL_RUN = re.compile("[\uAC00-\uD7A3]+")
_LATIN_WORD_ART_RE = re.compile(r"[A-Za-z\u00C0-\u024F\u1E00-\u1EFF]{2,}")
_LATIN_CH_ART_RE = re.compile(r"[A-Za-z\u00C0-\u024F\u1E00-\u1EFF]")
_HAS_LETTER_RE = re.compile(r"[^\W\d_]", re.U)
_PAREN_GLOSS_RE = re.compile(r"[(（]([^()（）\r\n]{1,60})[)）]")
_ART_QUOTE_RE = re.compile(
    r'"([^"\r\n]{1,80})"|(?<![A-Za-z0-9_])\'([^\'\r\n]{1,80})\'(?![A-Za-z0-9_])'
    r'|“([^”\r\n]{1,80})”|‘([^’\r\n]{1,80})’|「([^」\r\n]{1,80})」|『([^』\r\n]{1,80})』'
)
_ARROW_SEP_RE = re.compile(r"\s*(?:→|↔|<->|->|=>)\s*")
_MD_SEP_ROW_RE = re.compile(r"^\|?[\s:|-]+\|?$")
_SENT_BREAK_ART_RE = re.compile(r"(?:[.!?]\s|[。！？])")
_HASH_PRAGMA_RE = re.compile(r"^#+\s*(?:-\*-|coding[:=]|noqa\b|type:\s|pragma:|pylint:|fmt:|isort:|ruff:)", re.I)
_CODE_SKIP_LINE_RE = re.compile(
    r"^\s*(?:import\b|from\s+\S+\s+import\b|export\s+.*\s+from\b|#include\b|using\b|package\b)"
    r"|\b(?:re\.compile|new\s+RegExp)\s*\("
)
_TEMPLATE_INTERP_RE = re.compile(r"\$\{[^{}\r\n]*\}")

_LOCK_FILES = {
    "package-lock.json", "pnpm-lock.yaml", "yarn.lock", "cargo.lock", "uv.lock",
    "poetry.lock", "composer.lock", "gemfile.lock", "bun.lock", "bun.lockb",
}
_DOC_EXTS = {".md", ".markdown", ".mdx", ".txt", ".rst", ".adoc", ".org"}
_CODE_C_EXTS = {
    ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".rs", ".go", ".java", ".kt", ".kts",
    ".c", ".h", ".cc", ".cpp", ".cxx", ".hpp", ".hh", ".cs", ".swift", ".scala",
    ".css", ".scss", ".less", ".jsonc", ".dart", ".zig", ".v", ".groovy", ".gradle",
}
_CODE_HASH_EXTS = {
    ".py", ".pyi", ".ipynb", ".rb", ".sh", ".bash", ".zsh", ".ps1", ".psm1",
    ".yaml", ".yml", ".toml", ".r", ".pl", ".pm", ".fish", ".mk", ".cmake",
}
_CODE_HASH_NAMES = {"dockerfile", "makefile", "rakefile", "gemfile", "justfile"}
_CODE_DASH_EXTS = {".sql", ".lua", ".hs", ".elm", ".ada", ".vhdl"}
_CODE_HTML_EXTS = {".html", ".htm", ".xml", ".xhtml", ".vue", ".svelte"}

_ART_IGNORE_TOOLS = {
    "read", "read_file", "grep", "glob", "ls", "find", "bash", "shell", "terminal",
    "exec_command", "web_fetch", "search_web",
}
_ART_EDIT_TOOLS = {
    "write", "edit", "multiedit", "multi_edit", "notebookedit", "notebook_edit",
    "write_file", "edit_file", "create_file", "replace_file_content", "multi_replace_file_content",
    "apply_patch", "patch", "str_replace", "str_replace_editor", "insert_edit_into_file",
}


def _artifact_mode(path):
    p = (path or "").strip().replace("\\", "/")
    if not p:
        return "doc"
    base = p.rsplit("/", 1)[-1].lower()
    if base.endswith((".min.js", ".min.css", ".min.mjs", ".map")) or base in _LOCK_FILES:
        return None
    ext = ("." + base.rsplit(".", 1)[1]) if "." in base else ""
    if ext in _DOC_EXTS:
        return "doc"
    if ext in _CODE_C_EXTS:
        return "code-c"
    if ext in _CODE_HASH_EXTS or base in _CODE_HASH_NAMES:
        return "code-hash"
    if ext == ".php":
        return "code-php"
    if ext in _CODE_DASH_EXTS:
        return "code-dash"
    if ext in _CODE_HTML_EXTS:
        return "code-html"
    if ext == ".json":
        return "code-json"
    return None


def _artifact_non_latin_tokens(text):
    tokens = set(_HANGUL_SYL_RUN.findall(text)) | set(_KANA_RUN.findall(text)) | set(_HAN_RUN.findall(text))
    for s, rx in _SCRIPT_RE.items():
        for m in rx.finditer(text):
            if s != "greek" or len(m.group(0)) >= 3:
                tokens.add(m.group(0))
    return tokens


def _strip_frontmatter(text):
    lines = text.split("\n")
    if not lines:
        return text
    first = lines[0][:-1] if lines[0].endswith("\r") else lines[0]
    if first != "---":
        return text
    for i in range(1, len(lines)):
        cur = lines[i][:-1] if lines[i].endswith("\r") else lines[i]
        if cur == "---":
            return "\n" * (i + 1) + "\n".join(lines[i + 1:])
    return text


def _scan_segment_mixed(seg, allowed):
    if not seg or not seg.strip():
        return []
    ko_runs = list(_HANGUL_SYL_RUN.finditer(seg))
    kana_runs = list(_KANA_RUN.finditer(seg))
    han_runs = list(_HAN_RUN.finditer(seg))
    other_runs = {}
    for s, rx in _SCRIPT_RE.items():
        ms = [m for m in rx.finditer(seg) if s != "greek" or len(m.group(0)) >= 3]
        if ms:
            other_runs[s] = ms
    ko_n = sum(len(m.group(0)) for m in ko_runs)
    kana_n = sum(len(m.group(0)) for m in kana_runs)
    han_n = sum(len(m.group(0)) for m in han_runs)
    other_n = {s: sum(len(m.group(0)) for m in other_runs.get(s, ())) for s in _SCRIPT_RANGES}
    top_other = max(other_n, key=other_n.get)
    top_other_n = other_n[top_other]
    latin_cnt = len(_LATIN_CH_ART_RE.findall(seg))
    latin_words = _LATIN_WORD_ART_RE.findall(seg)
    non_latin_n = ko_n + kana_n + han_n + sum(other_n.values())

    dom = None
    if (kana_n >= 2 and kana_n * 3 >= han_n and kana_n >= ko_n and kana_n * 2 >= top_other_n) or (
        kana_n >= 1 and han_n >= 2 and ko_n == 0 and top_other_n == 0
    ):
        dom = "ja"
    elif ko_n >= 2 and ko_n >= han_n and ko_n * 2 >= top_other_n:
        dom = "ko"
    elif han_n >= 2 and han_n * 3 >= top_other_n and not (latin_cnt >= 24 and len(latin_words) >= 4 and han_n * 4 < latin_cnt):
        dom = "zh"
    elif top_other_n >= 3 and not (latin_cnt >= 24 and len(latin_words) >= 4 and top_other_n * 4 < latin_cnt):
        dom = top_other
    elif latin_cnt >= 16 and len(latin_words) >= 4 and 0 < non_latin_n * 4 < latin_cnt:
        dom = "latin"
    if not dom:
        return []

    def glued(a, b, dom_rx):
        before = seg[a - 1] if a > 0 else ""
        after = seg[b] if b < len(seg) else ""
        return bool((before and dom_rx.search(before)) or (after and dom_rx.search(after)))

    def script_ok(s):
        return any(_LANG_SCRIPT.get(l) == s for l in allowed)

    hits = []

    def add_match(m):
        a, b = m.start(), m.end()
        hits.append((a, b, m.group(0), seg[max(0, a - 20): b + 20].strip()))

    if dom == "ko":
        for m in kana_runs:
            if not ("ja" in allowed and not glued(m.start(), m.end(), _HANGUL_CH)):
                add_match(m)
        for m in han_runs:
            tok = m.group(0)
            if {"ja", "zh"} & allowed:
                if glued(m.start(), m.end(), _HANGUL_CH) or ("zh" not in allowed and any(c in _ZH_FUNC for c in tok)):
                    add_match(m)
            else:
                add_match(m)
        for s, ms in other_runs.items():
            for m in ms:
                if not (script_ok(s) and not glued(m.start(), m.end(), _HANGUL_CH)):
                    add_match(m)
    elif dom == "ja":
        for m in ko_runs:
            if not ("ko" in allowed and not glued(m.start(), m.end(), _KANA_RE)):
                add_match(m)
        if "zh" not in allowed and _JA_HAN:
            for m in han_runs:
                if any(ch not in _JA_HAN for ch in m.group(0)):
                    add_match(m)
        for s, ms in other_runs.items():
            for m in ms:
                if not (script_ok(s) and not glued(m.start(), m.end(), _KANA_RE)):
                    add_match(m)
    elif dom == "zh":
        for m in ko_runs:
            if not ("ko" in allowed and not glued(m.start(), m.end(), _HAN_RUN)):
                add_match(m)
        for m in kana_runs:
            if not ("ja" in allowed and not glued(m.start(), m.end(), _HAN_RUN)):
                add_match(m)
        for s, ms in other_runs.items():
            for m in ms:
                if not (script_ok(s) and not glued(m.start(), m.end(), _HAN_RUN)):
                    add_match(m)
    elif dom in _SCRIPT_RANGES:
        dom_rx = _SCRIPT_RE[dom]
        for m in ko_runs:
            if not ("ko" in allowed and not glued(m.start(), m.end(), dom_rx)):
                add_match(m)
        for m in kana_runs:
            if not ("ja" in allowed and not glued(m.start(), m.end(), dom_rx)):
                add_match(m)
        for m in han_runs:
            if not (({"ja", "zh"} & allowed) and not glued(m.start(), m.end(), dom_rx)):
                add_match(m)
        for s, ms in other_runs.items():
            if s != dom:
                for m in ms:
                    if not (script_ok(s) and not glued(m.start(), m.end(), dom_rx)):
                        add_match(m)
    elif dom == "latin":
        for m in ko_runs:
            if "ko" not in allowed:
                add_match(m)
        for m in kana_runs:
            if "ja" not in allowed:
                add_match(m)
        for m in han_runs:
            if not ({"ja", "zh"} & allowed):
                add_match(m)
        for s, ms in other_runs.items():
            if not script_ok(s):
                for m in ms:
                    add_match(m)

    hits.sort(key=lambda x: x[0])
    return hits


def _mask_artifact_unit(unit, allowed, allow_quotes):
    spans = (
        [(m.start(), m.end()) for m in _INLINE_CODE.finditer(unit)]
        + path_spans(unit)
        + _md_link_dests(unit)
    )
    chars = list(unit)
    for a, b in _merge_spans(spans):
        for k in range(a, b):
            chars[k] = " "
    u = "".join(chars)

    def blank_if_pure(m, inner):
        if inner and _HAS_LETTER_RE.search(inner) and not _scan_segment_mixed(inner, allowed):
            return " " * (m.end() - m.start())
        return m.group(0)

    def repl_paren(m):
        inner = m.group(1)
        if _SENT_BREAK_ART_RE.search(inner):
            return m.group(0)
        return blank_if_pure(m, inner)

    u = _PAREN_GLOSS_RE.sub(repl_paren, u)
    if allow_quotes:
        def repl_quote(m):
            inner = next((g for g in m.groups() if g is not None), "")
            return blank_if_pure(m, inner)
        u = _ART_QUOTE_RE.sub(repl_quote, u)
    return u


def _extract_code_strings(line, mode):
    out = []
    n = len(line)
    i = 0
    allow_single = mode != "code-json"
    allow_backtick = mode in ("code-c", "code-php")
    allow_triple = mode == "code-hash"
    while i < n:
        ch = line[i]
        if (mode in ("code-c", "code-php") and line.startswith(("//", "/*"), i)) or (
            mode in ("code-hash", "code-php") and ch == "#"
        ) or (mode == "code-dash" and line.startswith("--", i)):
            break
        if allow_triple and (line.startswith('"""', i) or line.startswith("'''", i)):
            q3 = line[i:i + 3]
            end = line.find(q3, i + 3)
            if end < 0:
                break
            out.append(line[i + 3:end])
            i = end + 3
            continue
        if ch == '"' or (ch == "'" and allow_single and (i == 0 or not re.match(r"[A-Za-z0-9_]", line[i - 1]))) or (
            ch == "`" and allow_backtick
        ):
            q = ch
            j = i + 1
            closed = False
            while j < n:
                c = line[j]
                if c == "\\" and j + 1 < n:
                    j += 2
                    continue
                if c == q:
                    closed = True
                    break
                j += 1
            if not closed:
                i += 1
                continue
            val = line[i + 1:j]
            if q == "`":
                val = _TEMPLATE_INTERP_RE.sub(" ", val)
            out.append(val)
            i = j + 1
            continue
        i += 1
    return out


def _split_md_table_cells(line):
    kept = []

    def hide(m):
        kept.append(m.group(0))
        return chr(0xE200 + len(kept) - 1)

    masked = _INLINE_CODE.sub(hide, line)
    raw_cells = re.split(r"(?<!\\)\|", masked)
    cells = []
    for cell in raw_cells:
        for k, piece in enumerate(kept):
            cell = cell.replace(chr(0xE200 + k), piece)
        if cell.strip():
            cells.append(cell)
    return cells


def check_artifact(new_text, old_text="", path="", allowed=frozenset()):
    """Find suspected intra-unit mixed-script leaks in edited/written file text.

    Never mutates files; returns up to 20 deduplicated ``(kind, token, snippet)``
    hits across ``artifact-doc``, ``artifact-comment``, and ``artifact-string``."""
    if not isinstance(new_text, str) or not new_text.strip():
        return []
    mode = _artifact_mode(path)
    if not mode:
        return []
    allowed = frozenset(allowed or ())
    old_text = old_text if isinstance(old_text, str) else ""
    old_lines = {l.strip() for l in old_text.splitlines() if l.strip()}
    old_tokens = _artifact_non_latin_tokens(old_text) if old_text else set()

    hits = []
    seen = set()

    def scan_unit(unit, kind, allow_quotes):
        if len(hits) >= 20 or not unit or not unit.strip():
            return
        masked = _mask_artifact_unit(unit, allowed, allow_quotes)
        for seg in _ARROW_SEP_RE.split(masked):
            if not seg or not seg.strip():
                continue
            for _, _, tok, snippet in _scan_segment_mixed(seg, allowed):
                if old_text and (tok in old_tokens or tok in old_text):
                    continue
                key = (kind, tok)
                if key not in seen:
                    seen.add(key)
                    hits.append((kind, tok, snippet))
                    if len(hits) >= 20:
                        return

    def scan_sentences(text, kind, allow_quotes):
        for a, b in _sentences(text):
            scan_unit(text[a:b], kind, allow_quotes)
            if len(hits) >= 20:
                return

    if mode == "doc":
        body = _strip_frontmatter(new_text)
        parts = _split_code_blocks(body)
        for idx in range(0, len(parts), 2):
            lines = parts[idx].splitlines()
            tech = technical_lines(lines)
            for j, line in enumerate(lines):
                if j in tech:
                    continue
                s = line.strip()
                if not s or s in old_lines:
                    continue
                if "|" in s and (s.startswith("|") or s.count("|") >= 2) and not _MD_SEP_ROW_RE.match(s):
                    for cell in _split_md_table_cells(line):
                        scan_unit(cell, "artifact-doc", True)
                        if len(hits) >= 20:
                            return hits
                else:
                    scan_sentences(line, "artifact-doc", True)
                    if len(hits) >= 20:
                        return hits
        return hits

    in_block = None
    for line in new_text.splitlines():
        s = line.strip()
        old_skip = not s or s in old_lines
        comment_body = None
        if in_block == "c":
            end = s.find("*/")
            if end >= 0:
                comment_body = s[:end].lstrip("* \t")
                in_block = None
            else:
                comment_body = s.lstrip("* \t")
        elif in_block == "html":
            end = s.find("-->")
            if end >= 0:
                comment_body = s[:end].strip()
                in_block = None
            else:
                comment_body = s
        elif mode in ("code-c", "code-php") and s.startswith("/*"):
            after = s[2:]
            end = after.find("*/")
            if end >= 0:
                comment_body = after[:end].strip(" *")
            else:
                comment_body = after.lstrip("* \t")
                in_block = "c"
        elif mode == "code-html" and s.startswith("<!--"):
            after = s[4:]
            end = after.find("-->")
            if end >= 0:
                comment_body = after[:end].strip()
            else:
                comment_body = after.strip()
                in_block = "html"
        elif mode in ("code-c", "code-php") and s.startswith("//"):
            comment_body = s.lstrip("/ \t")
        elif mode in ("code-hash", "code-php") and s.startswith("#"):
            if not s.startswith("#!") and not _HASH_PRAGMA_RE.match(s):
                comment_body = s.lstrip("# \t")
        elif mode == "code-dash" and s.startswith("--"):
            comment_body = s.lstrip("- \t")

        if old_skip:
            continue
        if comment_body is not None:
            if comment_body.strip():
                scan_sentences(comment_body, "artifact-comment", True)
                if len(hits) >= 20:
                    return hits
            continue
        if _CODE_SKIP_LINE_RE.search(line):
            continue
        for val in _extract_code_strings(line, mode):
            if len(val) < 3 or is_technical(val):
                continue
            for piece in re.split(r"\\[nr]", val):
                if piece.strip():
                    scan_sentences(piece, "artifact-string", False)
                    if len(hits) >= 20:
                        return hits
    return hits


def _parse_apply_patch(patch_text):
    edits = []
    cur_path = None
    old_lines = []
    new_lines = []

    def flush():
        nonlocal cur_path, old_lines, new_lines
        if cur_path is not None and new_lines:
            edits.append((cur_path, "\n".join(new_lines), "\n".join(old_lines)))
        cur_path = None
        old_lines = []
        new_lines = []

    for line in patch_text.splitlines():
        if line.startswith("*** Update File: "):
            flush()
            cur_path = line[len("*** Update File: "):].strip()
        elif line.startswith("*** Add File: "):
            flush()
            cur_path = line[len("*** Add File: "):].strip()
        elif line.startswith(("*** Delete File: ", "*** End Patch")):
            flush()
        elif line.startswith("*** Move to: "):
            cur_path = line[len("*** Move to: "):].strip()
        elif cur_path is not None:
            if line.startswith("@@") or line.startswith("\\ No newline"):
                continue
            if line.startswith("+") and not line.startswith("+++"):
                new_lines.append(line[1:])
            elif line.startswith("-") and not line.startswith("---"):
                old_lines.append(line[1:])
            elif line.startswith(" "):
                old_lines.append(line[1:])
                new_lines.append(line[1:])
    flush()
    return edits


def extract_artifact_edits(tool_name, tool_input):
    """Extract ``[(path, new_text, old_text)]`` edits from a host tool call payload."""
    name = (tool_name or "").strip().lower()
    if name in _ART_IGNORE_TOOLS:
        return []
    inp = tool_input
    if isinstance(inp, str):
        s = inp.strip()
        if s.startswith(("{", "[")):
            try:
                inp = json.loads(s)
            except ValueError:
                inp = s
    if isinstance(inp, str):
        return _parse_apply_patch(inp) if "*** Begin Patch" in inp else []
    if not isinstance(inp, dict):
        return []
    for k in ("patch", "input", "diff"):
        v = inp.get(k)
        if isinstance(v, str) and "*** Begin Patch" in v:
            return _parse_apply_patch(v)
    path = ""
    for k in ("file_path", "path", "filePath", "notebook_path", "target_file", "filename", "file"):
        v = inp.get(k)
        if isinstance(v, str) and v.strip():
            path = v.strip()
            break
    edits = []
    if isinstance(inp.get("edits"), list):
        for item in inp["edits"]:
            if not isinstance(item, dict):
                continue
            item_path = path
            for k in ("file_path", "path", "filePath", "target_file", "filename", "file"):
                v = item.get(k)
                if isinstance(v, str) and v.strip():
                    item_path = v.strip()
                    break
            new_text = next((item[k] for k in ("new_string", "new_str", "replacement", "new_text", "content", "new_source")
                             if isinstance(item.get(k), str) and item.get(k)), "")
            old_text = next((item[k] for k in ("old_string", "old_str", "target", "old_text")
                             if isinstance(item.get(k), str)), "")
            if new_text and (item_path or name in _ART_EDIT_TOOLS):
                edits.append((item_path, new_text, old_text))
        return edits
    new_text = next((inp[k] for k in ("new_string", "new_str", "replacement", "new_text", "content", "new_source")
                     if isinstance(inp.get(k), str) and inp.get(k)), "")
    old_text = next((inp[k] for k in ("old_string", "old_str", "target", "old_text")
                     if isinstance(inp.get(k), str)), "")
    if new_text and (path or name in _ART_EDIT_TOOLS):
        edits.append((path, new_text, old_text))
    return edits


def artifact_feedback(hits, path="", target="ko"):
    """Non-forcing advisory listing up to 8 distinct suspected mixed-script tokens."""
    words = []
    for h in hits:
        w = str(h[1]).strip()
        if w and w not in words:
            words.append(w)
    if not words:
        return ""
    shown = ", ".join("`%s`" % w for w in words[:8])
    label = (path or "").strip()
    if target == "ko":
        loc = "`%s`" % label if label else "편집한 파일"
        return ("[pure-language] %s에 다른 문자 체계가 섞인 것으로 보이는 표현이 있습니다: %s. "
                "의도한 표기라면 그대로 두고, 실수로 섞였다면 고쳐 주세요." % (loc, shown))
    if target == "ja":
        loc = "`%s`" % label if label else "編集したファイル"
        return ("[pure-language] %sに異なる文字体系が混入した疑いがあります: %s。"
                "意図的な表記ならそのままにし、誤混入なら修正してください。" % (loc, shown))
    if target == "zh":
        loc = "`%s`" % label if label else "编辑的文件"
        return ("[pure-language] %s中疑似混入了其他文字体系: %s。"
                "如有意保留请忽略，若为误混请修正。" % (loc, shown))
    loc = "`%s`" % label if label else "the edited file"
    return ("[pure-language] Suspected mixed-script text in %s: %s. "
            "If intentional, leave it as is; otherwise fix it." % (loc, shown))
