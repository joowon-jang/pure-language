"""Regression tests for pure-language (standard library only, no model calls).

    python -m unittest discover -s tests        # from the repository root
"""
import contextvars
import hashlib
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ["HERMES_HOME"] = tempfile.mkdtemp(prefix="pl-hermes-")   # isolated settings and logs

from engine import core as E  # noqa: E402
from engine import settings as S  # noqa: E402

# load the Hermes adapter as a package, the way Hermes does
_spec = importlib.util.spec_from_file_location("pure_language_hermes", os.path.join(ROOT, "__init__.py"),
                                               submodule_search_locations=[ROOT])
H = importlib.util.module_from_spec(_spec)
sys.modules["pure_language_hermes"] = H
_spec.loader.exec_module(H)

_MEMO = {}


def R(session, msg):
    return E.resolve_turn(_MEMO, session, msg, default="ko")


def c(text, target="ko", allowed=None):
    return E.clean(text, rewrite=False, target=target, allowed=frozenset(allowed or {target}), mark=True)[0]


class PathsStayIntact(unittest.TestCase):
    """File paths, URLs and MEDIA: lines name real files; the cleaner must not touch them."""

    def test_media_line_and_paths_unchanged(self):
        text = ("수정본입니다.\n\nMEDIA:C:\\Users\\me\\Downloads\\【KOREC専用】履歴書_JANG_JOOWON_v2.xlsx\n"
                "- 원본 C:\\Users\\x\\【KOREC専用】履歴書.xlsx 와 ~/.hermes/専用/a.txt 는 그대로입니다.")
        out, hits = E.clean(text, rewrite=False, target="ko", allowed=frozenset({"ko"}))
        self.assertEqual(out, text)
        self.assertEqual(hits, [])

    def test_leak_outside_the_path_is_still_fixed(self):
        out = c("파일 C:\\x\\専用.txt 는 専用 폴더에 있습니다.")
        self.assertIn("C:\\x\\専用.txt", out)
        self.assertNotIn(" 専用 폴더", out)

    def test_masked_path_keeps_the_line_length(self):
        # a long path used to keep the Korean words more than 40 characters away; masking it as one
        # character pulled them close and an English error message read as a leak
        line = ("> 드라이버 파일 삭제 실패(재부팅 후 다시): Access to the path "
                "'C:\\Windows\\System32\\AMDRyzenMasterDriver.sys' is denied.")
        words = [h[1] for h in E.clean(line, rewrite=False, target="ko", allowed=frozenset({"ko"}))[1]]
        self.assertNotIn("is denied", words)      # beyond the path: more than 40 characters from Hangul
        self.assertNotIn("is", words)

    def test_spans(self):
        cases = {
            "자세한 건 /usr/local/bin/hermes 참고.": ["/usr/local/bin/hermes"],
            "주소는 https://example.com/a(b) 입니다.": ["https://example.com/a(b)"],
            "(C:\\Users\\x\\a.txt) 확인": ["C:\\Users\\x\\a.txt"],
            "\\\\srv\\share\\a.pdf 와 ..\\x\\y": ["\\\\srv\\share\\a.pdf", "..\\x\\y"],
            "예/아니오, and/or, 1/2/3": [],
        }
        for line, want in cases.items():
            self.assertEqual([line[a:b] for a, b in E.path_spans(line)], want, line)

    def test_rewrite_must_keep_paths(self):
        orig = "파일 C:\\x\\専用.txt 를 check 하세요"
        self.assertFalse(E._structure_ok(orig, "파일 C:\\x\\전용.txt 를 확인하세요"))
        self.assertTrue(E._structure_ok(orig, "파일 C:\\x\\専用.txt 를 확인하세요"))

    def test_path_pattern_linear(self):
        for line in ("/" + "a" * 20000, "/a" * 10000 + " x", "C:\\" + "a\\" * 10000, "~/" + "a/" * 10000,
                     "MEDIA:" + "x" * 20000):
            start = time.perf_counter()
            E.path_spans(line)
            self.assertLess(time.perf_counter() - start, 0.1, line[:20])


class HostNoteSpeed(unittest.TestCase):
    """The host-notice patterns run on every user message: they must stay linear."""

    def _fast(self, text):
        start = time.perf_counter()
        E.strip_host_notes(text)
        return time.perf_counter() - start

    def test_tag_without_backtracking(self):
        line = "[A" + "-A" * 99
        self.assertEqual(len(line), 200)
        for text in (line, line + "] x", line + "]", "안녕\n" + line):
            self.assertLess(self._fast(text), 0.1, text[:30])

    def test_note_bounded(self):
        many = "\n".join(["[Note 메모"] * 2000) + "\n끝"
        self.assertLess(self._fast(many), 0.5)
        self.assertLess(self._fast("[Note " + "a" * 100000), 0.1)

    def test_notices_still_removed(self):
        msg = ("한국어로 답해 줘\n\n[System: The skills available changed.\nNow available:\n"
               "    - korean-only-output: Use for all replies]")
        self.assertEqual(E.strip_host_notes(msg), "한국어로 답해 줘")
        msg = "[OUT-OF-BAND USER MESSAGE — a direct message]\n확실하게 수정해.\n[/OUT-OF-BAND USER MESSAGE]"
        self.assertEqual(E.strip_host_notes(msg), "확실하게 수정해.")

    def test_attached_context_is_not_the_users_words(self):
        # Hermes appends an English note for every @file: attachment; it must not set the language
        msg = "@file:Downloads/【KOREC専用】履歴書_JANG_JOOWON.xlsx\n\n여기에 병역을 추가해줘.\n2018년9월입대 2020년4월전역\n대한민국 육군\n\n--- Attached Context ---\n\n📎 @file:Downloads/【KOREC専用】履歴書_JANG_JOOWON.xlsx (application/vnd.ms-excel, 557.8 KB) — binary file, not inlined as text. It is available on disk at `C:\\\\Users\\\\x\\\\a.xlsx`. Use your tools to work with it (read or convert it, extract its text, or view/render it as needed); do not tell the user the file type is unsupported."
        self.assertEqual(E.strip_host_notes(msg).splitlines()[-1], "대한민국 육군")
        self.assertEqual(E.resolve_turn({}, "s", msg, default="en")[0], "ko")
        warn = "고쳐 줘\n\n--- Context Warnings ---\n- @x: not expanded (maximum 8 @-references per message)"
        self.assertEqual(E.strip_host_notes(warn), "고쳐 줘")
        self.assertEqual(E.strip_host_notes("앞\n--- Attached Contexts ---\n뒤"), "앞\n--- Attached Contexts ---\n뒤")
        self.assertLess(self._fast("\n" * 20000 + "--- Attached Context ---"), 0.1)


class Korean(unittest.TestCase):
    def test_english_leaks(self):
        self.assertEqual(c("weight가 check 대상"), "비중이 확인 대상")
        self.assertEqual(c("check는데 문제없다"), "확인하는데 문제없다")
        self.assertEqual(c("상대가 기한을 gave다."), "상대가 기한을 줬다.")
        self.assertEqual(c("Weight가 중요합니다."), "비중이 중요합니다.")
        self.assertEqual(c("Actually 이건 중요해요."), "실제로 이건 중요해요.")

    def test_hanja(self):
        self.assertEqual(c("正当한 混入, 女子 대학, 列車, 比率, 労働 조건"),
                         "정당한 혼입, 여자 대학, 열차, 비율, 노동 조건")
        self.assertEqual(c("最常见的 결과"), "가장 흔한 결과")

    def test_untouched(self):
        for s in ["Next.js와 Go로 만든 GitHub 저장소", "docker로 띄우고 react로 만든다",
                  "IT 기업, COE 발급, https://a.b/docs, plugin.yaml", "순수 한국어 문장입니다.",
                  "예시는 `weight가` 처럼 코드로", "```\n中小企業 weight가\n```"]:
            self.assertEqual(c(s), s)

    def test_allowed_second_language(self):
        s = "문구: お忙しいところ恐れ入ります"
        self.assertEqual(c(s, "ko", {"ko", "ja"}), s)

    def test_english_phrase(self):
        self.assertIn("⚠", c("보통 one week 정도"))
        self.assertEqual(c("npm install 후 git push 하세요"), "npm install 후 git push 하세요")

    def test_other_script_leak(self):
        self.assertEqual(c("면접은 обычно 두 번"), "면접은 обычно⚠ 두 번")
        unmarked = E.clean("면접은 обычно 두 번", rewrite=False, target="ko", allowed=frozenset({"ko"}))[0]
        self.assertEqual(unmarked, "면접은 обычно 두 번")          # default: left as written


class OtherTargets(unittest.TestCase):
    def test_marks(self):
        self.assertIn("⚠", c("The offer is safe. 다만 the letter.", "en"))
        self.assertIn("⚠", c("這样的 ケース", "zh"))
        self.assertIn("⚠", c("交渉は可能です。这样的", "ja"))
        self.assertNotIn("⚠", c("一般的な交渉です。", "ja"))
        self.assertIn("⚠", c("El proceso dura, however the salary.", "es"))

    def test_cognates_kept(self):
        for s, t in [("Le point important est simple.", "fr"), ("Das ist auch was ich will, also bitte.", "de"),
                     ("Il processo è semplice e veloce.", "it")]:
            self.assertEqual(c(s, t), s)


class Detection(unittest.TestCase):
    CASES = {
        "일본 IT 기업 내정 알려줘": "ko", "How does hiring work in Japan?": "en",
        "日本の内定について教えて": "ja", "请介绍日本的内定流程": "zh",
        "مرحبا، كيف تعمل عملية التوظيف في الشركات اليابانية؟": "ar",
        "سلام، فرایند استخدام در شرکت‌های ژاپنی چگونه است؟": "fa",
        "שלום, איך עובד תהליך הגיוס בחברות יפניות?": "he",
        "สวัสดี กระบวนการรับสมัครงานในบริษัทญี่ปุ่นเป็นอย่างไร": "th",
        "जापानी आईटी कंपनियों में भर्ती प्रक्रिया कैसे काम करती है?": "hi",
        "Як працює процес найму в японських компаніях?": "uk",
        "Как проходит собеседование в японской компании?": "ru",
        "Come funziona il processo di assunzione nelle aziende giapponesi?": "it",
        "Quy trình tuyển dụng ở công ty Nhật như thế nào?": "vi",
        "Wie funktioniert der Bewerbungsprozess in japanischen Firmen?": "de",
    }

    def test_detect(self):
        for text, lang in self.CASES.items():
            self.assertEqual(E.detect_language(text), lang, text)

    def test_commands(self):
        self.assertEqual(R("t1", "앞으로는 영어로 대답해줘")[0], "en")
        self.assertEqual(R("t1", "연봉 협상 팁 알려줘")[0], "en")      # sticky
        self.assertEqual(R("t1", "다시 한국어로 대답해")[0], "ko")
        self.assertEqual(R("t2", "이번에는 영어로 답해줘")[0], "en")
        self.assertEqual(R("t2", "고마워")[0], "ko")                  # one-off
        t, allowed, _ = R("t3", "일본어로 메일 초안 만들어줘")
        self.assertEqual((t, "ja" in allowed), ("ko", True))
        t, allowed, _ = R("t4", "> 内定のご連絡、誠にありがとうございます。\n이 문장 무슨 뜻이야?")
        self.assertEqual((t, "ja" in allowed), ("ko", True))


class Hermes(unittest.TestCase):
    def test_background_turn_untouched(self):
        # a review fork shares the session but fires no pre_llm_call for its turn
        H._on_pre_llm(session_id="s", user_message="질문", turn_id="T1")
        self.assertIsNone(H._on_transform(response_text="English summary with 中小企業", session_id="s",
                                          turn_id="T2"))
        out = H._on_transform(response_text="中小企業 오퍼", session_id="s", turn_id="T1")
        self.assertEqual(out, "중소기업 오퍼")

    def test_register(self):
        seen = {}

        class Ctx:
            llm = None

            def register_auxiliary_task(self, key, **kw):
                seen["task"] = key

            def register_hook(self, name, cb, **kw):
                seen.setdefault("hooks", []).append(name)

            def register_middleware(self, kind, cb):
                seen.setdefault("middleware", []).append(kind)

        H.register(Ctx())
        self.assertEqual(seen["task"], "pure_language_rewrite")
        self.assertEqual(seen["hooks"], ["pre_llm_call", "post_tool_call", "transform_tool_result",
                                         "on_interim_message", "transform_llm_output"])
        self.assertEqual(seen["middleware"], ["llm_request"])

    def test_rewrite_task_turns_reasoning_off(self):
        # A reasoning model on the main slot (local Qwen with effort xhigh) spent 77 s and 3,745
        # thinking tokens on one line: the 15 s rewrite could never finish. The slot asks for no
        # reasoning by default; the user's auxiliary.pure_language_rewrite block still wins.
        seen = {}

        class Ctx:
            llm = None

            def register_auxiliary_task(self, key, **kw):
                seen.update(kw)

            def register_hook(self, name, cb, **kw):
                pass

        H.register(Ctx())
        self.assertEqual(seen["defaults"], {"reasoning_effort": "none"})
        self.assertTrue(H._TASK_OK)

    def test_rewrite_task_on_host_without_defaults(self):
        calls = []

        class Ctx:
            llm = None

            def register_auxiliary_task(self, key, *, display_name, description):
                calls.append(key)

            def register_hook(self, name, cb, **kw):
                pass

        H.register(Ctx())
        self.assertEqual(calls, ["pure_language_rewrite"])   # retried without defaults
        self.assertTrue(H._TASK_OK)

    def test_progress_note_feedback(self):
        H._on_pre_llm(session_id="n", user_message="이 계정을 지워 줘", turn_id="N1")
        first = H._on_tool_result(result="ok", session_id="n", turn_id="N1")
        self.assertIn("[출력 규칙] 진행 설명까지", first)
        H._on_interim(text="Deleting it. If the feature runs again, Windows will recreate it.",
                      session_id="n", turn_id="N1")
        fixed = H._on_tool_result(result="done", session_id="n", turn_id="N1")
        self.assertIn("방금 쓴 진행 설명이 한국어가 아니었다", fixed)
        # a Korean note brings back the normal one-line rule
        H._on_interim(text="계정을 지웠습니다. 남은 폴더를 확인하겠습니다.", session_id="n", turn_id="N1")
        self.assertIn("[출력 규칙] 진행 설명까지", H._on_tool_result(result="x", session_id="n", turn_id="N1"))
        # the next turn starts with the full rule
        guard = H._on_pre_llm(session_id="n", user_message="고마워", turn_id="N2")
        self.assertIn("legally 검토", guard)

    def test_history_note_leak(self):
        history = [{"role": "user", "content": "지워 줘"},
                   {"role": "assistant", "content": "Deleting it now, then checking the folder.",
                    "tool_calls": [{"id": "1"}]},
                   {"role": "tool", "content": "ok"},
                   {"role": "assistant", "content": "지웠습니다."}]
        guard = H._on_pre_llm(session_id="h", user_message="다음은?", turn_id="H1", conversation_history=history)
        self.assertIn("legally 검토", guard)
        self.assertIn("앞선 진행 설명 중", H._on_tool_result(result="ok", session_id="h", turn_id="H1"))
        self.assertIn("[출력 규칙] 진행 설명까지", H._on_tool_result(result="ok", session_id="h", turn_id="H1"))

    def test_request_notes_in_answer_language(self):
        note = "Deleting it now, then I will check the remaining folder."
        fixed = "지금 지우고, 남은 폴더를 확인하겠습니다."
        calls = []
        saved = H._rewriter
        H._rewriter = lambda lines, *a: (calls.append(list(lines)), [fixed] * len(lines))[1]
        try:
            H._on_pre_llm(session_id="m", user_message="이 계정 지워 줘", turn_id="M1")
            chat = {"messages": [{"role": "user", "content": "지워 줘"},
                                 {"role": "assistant", "content": note, "tool_calls": [{"id": "1"}]},
                                 {"role": "tool", "content": "ok"},
                                 {"role": "assistant", "content": "Done. The account is gone and nothing remains."}]}
            out = H._on_llm_request(request=chat, session_id="m", turn_id="M1")
            self.assertEqual(out["request"]["messages"][1]["content"], fixed)
            self.assertNotEqual(out["request"]["messages"][3]["content"], fixed)   # a final answer: not a note
            anth = {"messages": [{"role": "assistant", "content": [{"type": "text", "text": note},
                                                                   {"type": "tool_use", "id": "1"}]}]}
            out = H._on_llm_request(request=anth, session_id="m", turn_id="M1")
            self.assertEqual(out["request"]["messages"][0]["content"][0]["text"], fixed)
            resp = {"input": [{"type": "message", "role": "assistant",
                               "content": [{"type": "output_text", "text": note}]},
                              {"type": "function_call", "name": "x"}]}
            out = H._on_llm_request(request=resp, session_id="m", turn_id="M1")
            self.assertEqual(out["request"]["input"][0]["content"][0]["text"], fixed)
            self.assertEqual(len(calls), 1)                  # cached after the first rewrite
            korean = {"messages": [{"role": "assistant", "content": fixed, "tool_calls": [{"id": "1"}]}]}
            self.assertIsNone(H._on_llm_request(request=korean, session_id="m", turn_id="M1"))
        finally:
            H._rewriter = saved

    def test_held_note_shown_in_answer_language(self):
        """transform_interim_message (held turns): a wrong-language note is rewritten before it is
        shown; a Korean note passes unchanged; one that stays foreign is dropped."""
        saved = H._rewriter
        try:
            H._on_pre_llm(session_id="hn", user_message="이 파일 읽어 줘", turn_id="HN1")
            H._rewriter = lambda lines, *a: ["파일 내용을 읽어 보겠습니다."] * len(lines)
            self.assertEqual(H._on_interim_transform(text="Let me read the file contents now.",
                                                     session_id="hn", turn_id="HN1"),
                             "파일 내용을 읽어 보겠습니다.")
            self.assertIsNone(H._on_interim_transform(text="오류가 나서 메시지를 확인하겠습니다.",
                                                      session_id="hn", turn_id="HN1"))
            H._rewriter = lambda lines, *a: None             # the model call failed
            self.assertEqual(H._on_interim_transform(text="An error occurred; let me check the message.",
                                                     session_id="hn", turn_id="HN1"), "")
            path = "MEDIA:C:\\x\\【KOREC専用】履歴書.xlsx 파일을 만들었습니다."
            self.assertIsNone(H._on_interim_transform(text=path, session_id="hn", turn_id="HN1"))
        finally:
            H._rewriter = saved

    def test_register_held_interim_hook(self):
        seen = []

        class Ctx:
            llm = None

            def register_auxiliary_task(self, key, **kw):
                pass

            def register_hook(self, name, cb, **kw):
                seen.append((name, kw.get("hold_stream", False)))

            def register_middleware(self, kind, cb):
                pass

        H._CFG["hold_stream"] = True
        try:
            H.register(Ctx())
        finally:
            H._CFG._override.pop("hold_stream", None)
        self.assertIn(("transform_llm_output", True), seen)
        self.assertIn(("transform_interim_message", False), seen)

    def test_tool_result_reminder(self):
        H._on_pre_llm(session_id="s", user_message="작업 관리자에서 이 프로세스가 뭔지 알아봐 줘", turn_id="R1")
        out = H._on_tool_result(tool_name="terminal", result='{"output": "Name  Id  CPU"}',
                                session_id="s", turn_id="R1")
        self.assertTrue(out.startswith('{"output": "Name  Id  CPU"}\n\n[출력 규칙]'))
        # the state survives for the final answer
        self.assertIn(("turn", "R1"), H._STATE)
        # a background turn (no pre_llm_call) is left alone
        self.assertIsNone(H._on_tool_result(result="x", session_id="s", turn_id="R2"))

    def test_tool_result_reminder_english(self):
        H._on_pre_llm(session_id="e", user_message="please explain what this process does", turn_id="R3")
        self.assertIsNone(H._on_tool_result(result="plain English output", session_id="e", turn_id="R3"))
        self.assertIn("[Output rule]", H._on_tool_result(result="결과: 정상", session_id="e", turn_id="R3"))


class Structure(unittest.TestCase):
    def test_structure_guard(self):
        self.assertTrue(E._structure_ok("- `x` 와 weight", "- `x` 와 비중"))
        self.assertFalse(E._structure_ok("- `x` 와 weight", "`x` 와 비중"))
        self.assertFalse(E._structure_ok("| a | weight |", "a 비중"))
        self.assertFalse(E._structure_ok("see `code`", "see code"))


PASTE = ("PS C:\\Windows\\System32> & 'C:\\Program Files\\WindowsApps\\cdb.exe' -z C:\\dump.dmp "
         "-c \"lm m vgk*; q\" | Select-String vgk\n>>\n\n11: kd> cdb: Reading initial command 'lm m vgk*; q'\n\n"
         "이렇게 명령어 결과를 보여준 것처럼 맥락에 따라 다른 언어가 필요할 수 있어. 수정 가능할까?")
TOOL = ("11: kd> cdb: Reading initial command 'lm m vgk*; q'\nAccess is denied.\n"
        "fffff806`1a2b0000 fffff806`1a5c0000   vgk        (deferred)\n中小企業の採用ページです")


class TechnicalContext(unittest.TestCase):
    def test_pasted_terminal_is_not_a_language(self):
        target, allowed, _ = E.resolve_turn({}, "p", PASTE, default="en")
        self.assertEqual(target, "ko")
        self.assertEqual(allowed, frozenset({"ko"}))      # was misread as Polish

    def test_technical_lines(self):
        for l in ["PS C:\\> dir", "$ npm install", "11: kd> !analyze -v", ">>> import os",
                  "Traceback (most recent call last):", '  File "a.py", line 3, in <module>',
                  "0x20001 Arg1=0x28 (I/O MMU)", "2026-11-25 17:55:01 ERROR boot failed",
                  "joowon@box:~/src$ make"]:
            self.assertTrue(E.is_technical(l), l)
        for l in ["보통 일주일 걸립니다.", "Open the file and restart it.", "- `config.yaml`의 설정",
                  "| 도구 | 설치 |", "> 인용문입니다", "## 요약"]:
            self.assertFalse(E.is_technical(l), l)

    def test_quoted_output_kept_leaks_still_caught(self):
        ans = ("11: kd> cdb: Reading initial command 'lm m vgk*; q'\n"
               "결과에 \"Reading initial command 'lm m vgk*; q'\"만 있고 모듈 줄이 없습니다.\n"
               "권한 오류로 Access is denied. 라는 메시지가 보였습니다.\n"
               "그 페이지는 中小企業 대상이고 보통 one week 걸립니다.")
        out, hits = E.clean(ans, set(), set(), rewrite=False, target="ko", allowed={"ko"},
                            user_text="실행해줘", context=TOOL, mark=True)
        lines = out.split("\n")
        self.assertEqual(lines[:3], ans.split("\n")[:3])
        self.assertIn("중소기업", lines[3])            # a short word from the source is still a leak
        self.assertIn("one week⚠", lines[3])

    def test_without_context_error_text_is_a_leak(self):
        _, hits = E.clean("권한 오류로 Access is denied 라는 메시지가 보였습니다.", set(), set(),
                          rewrite=False, target="ko", allowed={"ko"})
        self.assertTrue(hits)

    def test_hermes_tool_output_exempt(self):
        H._on_pre_llm(session_id="t", user_message="덤프 확인해줘", turn_id="Q1")
        H._on_post_tool(tool_name="terminal", result=TOOL, session_id="t", turn_id="Q1")
        ans = "출력은 \"Reading initial command 'lm m vgk*; q'\" 한 줄뿐입니다."
        self.assertIsNone(H._on_transform(response_text=ans, session_id="t", turn_id="Q1"))

    def test_quoted_commit_and_bullet_output_exempt(self):
        git_out = "cf75bfb 2026-11-28 feat(runtimes,downloads): pause engine downloads and add clear-all\nAccess is denied."
        for ans in (
            "- `모두 지우기`는 커밋 `cf75bfb`(2026-11-28, \"feat(runtimes,downloads): pause engine downloads and add clear-all\")로 들어왔고, 현재 HEAD(`main`)에 포함돼 있습니다.",
            "- `모두 지우기`는 커밋 `cf75bfb`(2026-11-28, feat(runtimes,downloads): pause engine downloads and add clear-all)로 들어왔습니다.",
            "- Access is denied. 입니다.",
        ):
            out, hits = E.clean(ans, set(), set(), rewrite=False, target="ko", allowed={"ko"},
                                user_text="확인해줘", context=git_out, mark=True)
            self.assertEqual((out, hits), (ans, []), ans)
        # short words lifted from tool output are still caught
        _, short_hits = E.clean("이건 downloads를 봅니다.", set(), set(), rewrite=False, target="ko",
                                allowed={"ko"}, user_text="확인해줘", context=git_out)
        self.assertEqual([h[1] for h in short_hits], ["downloads"])

    def test_phrase_does_not_duplicate_contained_words(self):
        out, hits = E.clean("pause engine downloads and add clear-all 입니다.", set(), set(),
                            rewrite=False, target="ko", allowed={"ko"}, mark=True)
        self.assertEqual([h[1] for h in hits], ["pause engine downloads and add clear-all"])
        self.assertEqual(out, "pause engine downloads and add clear-all⚠ 입니다.")

    def test_verbatim_spans_linear_on_long_comma_line(self):
        long_line = "접두어 " + ", ".join(["word"] * 4000) + " 끝."
        start = time.perf_counter()
        spans = E._verbatim_spans(long_line, "ko", "unrelated tool output")
        self.assertLess(time.perf_counter() - start, 0.1)
        self.assertEqual(spans, [])


WPR = ("PS C:\\Windows\\System32> wpr -status\r\n\r\nMicrosoft Windows Performance Recorder Version 10.0.26100 "
       "(CoreSystem)\r\nCopyright (c) 2024 Microsoft Corporation. All rights reserved.\r\n\r\n"
       "WPR recording is in progress...\r\n\r\nTime since start        : 00:00:15\r\nDropped event           : 0")
EN_ANSWER = ("Tracing is running, in memory mode with no dropped events.\n\n"
             "- **It starts on its own at boot.** `C:\\ProgramData\\trace.log` shows a successful start at 22:35.\n"
             "- **Use the computer as usual.** If a GPU timeout happens again, just tell me.\n\n"
             "```powershell\n& 'C:\\scratch\\wpr_remove.ps1'\n```\n\n"
             "The most important item still open is changing your passwords.")


class PastedOutputOnly(unittest.TestCase):
    def test_output_only_message_keeps_language(self):
        memo = {}
        E.resolve_turn(memo, "w", "추적 설정 확인해줘", default="en")
        target, allowed, _ = E.resolve_turn(memo, "w", WPR, default="en")
        self.assertEqual((target, allowed), ("ko", frozenset({"ko"})))

    def test_prompt_block_then_question(self):
        target, _, _ = E.resolve_turn({}, "q", "PS C:\\> dir\nVolume in drive C has no label\n\nWhy does this fail?",
                                      default="ko")
        self.assertEqual(target, "en")


class WholeAnswer(unittest.TestCase):
    def test_detects_english_answer(self):
        self.assertEqual(E.wrong_language(EN_ANSWER, "ko", {"ko"}), "en")
        ok = ("추적은 잘 돌고 있습니다(`Dropped event : 0`).\n\n```\nWPR recording is in progress...\n"
              "Time since start : 00:00:15\n```\n- `C:\\trace.log`를 보면 정상입니다.")
        self.assertIsNone(E.wrong_language(ok, "ko", {"ko"}))
        self.assertIsNone(E.wrong_language(EN_ANSWER, "en", {"en"}))
        self.assertIsNone(E.wrong_language(EN_ANSWER, "ko", {"ko", "en"}))

    def test_rewrites_whole_answer_keeping_code(self):
        def fake(lines, target, allowed, sample):
            return [E._PREFIX_RE.match(l).group(0) + "한국어 문장 " + " ".join(E._INLINE_CODE.findall(l))
                    for l in lines]
        out, hits = E.clean(EN_ANSWER, target="ko", allowed={"ko"}, rewriter=fake)
        self.assertNotIn("Tracing", out)
        self.assertIn("- 한국어 문장 `C:\\ProgramData\\trace.log`", out)
        self.assertIn("& 'C:\\scratch\\wpr_remove.ps1'", out)
        self.assertEqual(hits[0][:2], ("whole-rewrite", "en"))

    def test_failed_rewrite_leaves_answer_untouched(self):
        def boom(*a):
            raise TimeoutError
        out, _ = E.clean(EN_ANSWER, target="ko", allowed={"ko"}, rewriter=boom)
        self.assertEqual(out, EN_ANSWER)          # no ⚠ sprinkled over every word
        self.assertEqual(E.leaks(EN_ANSWER, target="ko", allowed={"ko"})[0][0], "whole-mark")


class Cost(unittest.TestCase):
    def test_short_guard_by_default(self):
        for lang in ("ko", "en", "ja", "zh", "fr", "th"):
            self.assertLess(len(E.guard_for(lang, frozenset({lang}))), 200, lang)
            self.assertGreater(len(E.guard_for(lang, frozenset({lang}), full=True)),
                               len(E.guard_for(lang, frozenset({lang}))))

    def test_hermes_full_guard_only_after_leak(self):
        g1 = H._on_pre_llm(session_id="g", user_message="연봉 협상 팁 알려줘", turn_id="G1")
        self.assertLess(len(g1), 110)
        H._on_transform(response_text="보통 one week 걸리고 中小企業 기준입니다.", session_id="g", turn_id="G1")
        g2 = H._on_pre_llm(session_id="g", user_message="그럼 신입은?", turn_id="G2")
        self.assertGreater(len(g2), 200)
        H._on_transform(response_text="신입은 보통 두 번입니다.", session_id="g", turn_id="G2")
        g3 = H._on_pre_llm(session_id="g", user_message="경력은?", turn_id="G3")
        self.assertLess(len(g3), 110)

    def test_only_leaking_sentences_are_sent(self):
        sent = []

        def fake(lines, target, allowed, sample):
            sent.extend(lines)
            return [l.replace("tricky한", "까다로운") for l in lines]
        line = ("설정 파일은 기본 폴더에 있습니다. 이 설정은 꽤 tricky한 편이라 주의해야 합니다. "
                "변경 후에는 다시 시작해야 합니다. 나머지는 기본값으로 두면 됩니다.")
        out, _ = E.clean(line, target="ko", allowed={"ko"}, rewriter=fake)
        self.assertEqual(sent, ["이 설정은 꽤 tricky한 편이라 주의해야 합니다."])
        self.assertEqual(out, line.replace("tricky한", "까다로운"))

    def test_rewrite_budget(self):
        self.assertLess(len(E.rewrite_instructions("ko", frozenset({"ko"}), "")), 260)
        self.assertEqual(E.rewrite_max_tokens(["가" * 10]), 84)


class WovenIn(unittest.TestCase):
    """Allowed languages may be quoted, not woven into Korean sentences."""
    JA = frozenset({"ko", "ja"})

    def c(self, text, allowed):
        return E.clean(text, set(), set(), rewrite=False, target="ko", allowed=allowed, mark=True)

    def test_gloss(self):
        self.assertEqual(self.c("일본의 内定(내정) 취소", self.JA)[0], "일본의 내정(`内定`) 취소")
        self.assertEqual(self.c("일본의 内定(내정) 취소", frozenset({"ko"}))[0], "일본의 내정 취소")

    def test_glued_run_is_a_leak_even_if_allowed(self):
        out, hits = self.c("다릅니다. 日本の中途採用에서는 서명을 요구합니다.", self.JA)
        self.assertNotIn("中途採用", out)
        self.assertTrue(hits)

    def test_chinese_grammar_with_only_japanese_allowed(self):
        out, hits = self.c("1. **취소理由是 서면으로 요구합니다.**", self.JA)
        self.assertIn("是⚠", out)

    def test_quotes_stay(self):
        line = "판례는 `始期付解約権留保付労働契約`으로 봅니다. 「お忙しいところ」 같은 표현"
        self.assertEqual(self.c(line, self.JA), (line, []))

    def test_standalone_prose_word(self):
        out, hits = self.c(" legally 다음을 순서대로 검토할 수 있습니다.", frozenset({"ko"}))
        self.assertIn("legally⚠", out)
        for ok in ("msiexec 인자 오류로 실패했습니다.", "npm install 후 git push 하세요", "cron 작업이 돌았습니다"):
            self.assertEqual(self.c(ok, frozenset({"ko"}))[0], ok)


class Guard(unittest.TestCase):
    def test_asks_for_korean_terms_not_bare_originals(self):
        g = E.guard_for("ko", frozenset({"ko"}))
        self.assertIn("한국어로 옮기", g)
        self.assertIn("내정 취소(`内定取消し`)", g)
        self.assertNotIn("원문은 백틱 안에 쓴다", g)   # that wording produced answers full of bare Japanese terms

    def test_pasted_languages_are_not_advertised(self):
        msg = ("참고용으로 붙여줄게.\nI now have thorough information. Let me compose the answer.\n"
               "内定は始期付解約権留保付労働契約が成立したものとされる。\n\n이런 식이야")
        g = H._on_pre_llm(session_id="pa", user_message=msg, turn_id="PA1")
        self.assertNotIn("허용", g)
        self.assertIn("ja", H._STATE[("turn", "PA1")]["allowed"])   # still tolerated as quotes
        g = H._on_pre_llm(session_id="pb", user_message="일본어로 메일 초안 써줘", turn_id="PB1")
        self.assertIn("일본어", g)


class Deadline(unittest.TestCase):
    def setUp(self):
        H._BREAKER.update(until=0.0, fails=0)
        self.saved = (H._CTX, H._call_model, H._CFG["timeout"])

    def tearDown(self):
        H._CTX, H._call_model, H._CFG["timeout"] = self.saved
        H._BREAKER.update(until=0.0, fails=0)

    def test_slow_model_falls_back_in_time_and_pauses(self):
        import time as _t

        class Ctx:
            llm = object()
        H._CTX = Ctx()
        H._CFG["timeout"] = 5
        H._call_model = lambda *a: (_t.sleep(8), ["x"])[1]
        H._on_pre_llm(session_id="d", user_message="설정 알려줘", turn_id="D1")
        t0 = _t.time()
        out = H._on_transform(response_text="반영까지 보통 one week 정도 걸립니다.", session_id="d", turn_id="D1")
        self.assertLess(_t.time() - t0, 7)               # well under Hermes' 30 s hook limit
        self.assertIsNone(out)                            # unfixed words are left as written
        # one slow call (a busy local GPU) must not switch rewrites off for every session
        self.assertEqual(H._BREAKER["until"], 0.0)
        H._on_pre_llm(session_id="d", user_message="또?", turn_id="D2")
        t0 = _t.time()
        H._on_transform(response_text="이것도 tricky한 부분입니다.", session_id="d", turn_id="D2")
        self.assertGreater(_t.time() - t0, 4)            # tried again
        self.assertGreater(H._BREAKER["until"], _t.time())  # second failure in a row: pause
        self.assertLessEqual(H._BREAKER["until"] - _t.time(), H._PAUSE)
        self.assertLessEqual(H._PAUSE, 120)
        H._on_pre_llm(session_id="d", user_message="또또?", turn_id="D3")
        t0 = _t.time()
        H._on_transform(response_text="이번에도 tricky한 부분입니다.", session_id="d", turn_id="D3")
        self.assertLess(_t.time() - t0, 1)               # paused: no third wait

    def test_success_resets_failure_count(self):
        class Ctx:
            llm = object()
        H._CTX = Ctx()
        H._BREAKER["fails"] = 1
        H._call_model = lambda lines, *a: ["고쳐진 줄"] * len(lines)
        self.assertEqual(H._rewriter(["a one week"], "ko", frozenset({"ko"}), ""), ["고쳐진 줄"])
        self.assertEqual(H._BREAKER["fails"], 0)
        self.assertEqual(H._BREAKER["until"], 0.0)


class CliHooks(unittest.TestCase):
    """hooks/run.py as Claude Code and Codex call it (stdin JSON -> stdout JSON)."""

    def run_hook(self, event, payload, env_extra):
        env = dict(os.environ, **env_extra)
        p = subprocess.run([sys.executable, os.path.join(ROOT, "hooks", "run.py"), event],
                           input=json.dumps(payload).encode("utf-8"), capture_output=True, env=env, timeout=60)
        self.assertEqual(p.returncode, 0, p.stderr.decode("utf-8", "replace"))
        out = p.stdout.decode("utf-8").strip()
        return json.loads(out) if out else None

    def setUp(self):
        self.data = tempfile.mkdtemp(prefix="pl-data-")
        self.home = tempfile.mkdtemp(prefix="pl-home-")
        with open(os.path.join(self.home, "pure-language.json"), "w", encoding="utf-8") as fh:
            json.dump({"default_language": "ko"}, fh)

    def test_claude(self):
        env = {"CLAUDE_PLUGIN_DATA": self.data, "CLAUDE_CONFIG_DIR": self.home}
        out = self.run_hook("prompt", {"session_id": "c1", "prompt": "면접은 몇 번 하나요?"}, env)
        self.assertIn("한국어로 쓴다", out["hookSpecificOutput"]["additionalContext"])
        self.assertIsNone(self.run_hook("stop", {"session_id": "c1", "stop_hook_active": False,
                                                 "last_assistant_message": "보통 두 번입니다."}, env))
        out = self.run_hook("stop", {"session_id": "c1", "stop_hook_active": False,
                                     "last_assistant_message": "보통 one week 걸리고 中小企業 기준이며 tricky한 부분과 salary 협의가 있습니다."}, env)
        self.assertEqual(out["decision"], "block")
        ctx = out["reason"]
        self.assertIn("Korean", ctx)
        self.assertIn("one week", ctx)
        # the reply cannot be changed: only the replacements, never its sentences again
        self.assertIn("Do not write the reply or any of its sentences again", ctx)
        self.assertIsNone(self.run_hook("stop", {"session_id": "c1", "stop_hook_active": True,
                                                 "last_assistant_message": "one week"}, env))

    def test_claude_task_notification_keeps_turn(self):
        env = {"CLAUDE_PLUGIN_DATA": self.data, "CLAUDE_CONFIG_DIR": self.home}
        self.run_hook("prompt", {"session_id": "c2", "prompt": "근본적인 수정으로 고치고 테스트도 작성해줘"}, env)
        out = self.run_hook("prompt", {"session_id": "c2", "prompt": NotACommand.TASK_NOTE}, env)
        self.assertIn("한국어로 쓴다", out["hookSpecificOutput"]["additionalContext"])
        # the user's request stays the turn's text for the Stop check
        state = [f for f in os.listdir(self.data) if f.startswith("session-")]
        with open(os.path.join(self.data, state[0]), encoding="utf-8") as fh:
            self.assertEqual(json.load(fh)["turn"]["text"], "근본적인 수정으로 고치고 테스트도 작성해줘")
        out = self.run_hook("stop", {"session_id": "c2", "stop_hook_active": False,
                                     "last_assistant_message": "Everything passes. Now I'll review the full change before reporting."}, env)
        self.assertEqual(out["decision"], "block")

    def test_codex(self):
        env = {"PLUGIN_DATA": self.data, "CODEX_HOME": self.home, "PLUGIN_ROOT": ROOT}
        out = self.run_hook("prompt", {"session_id": "x1", "turn_id": "t1",
                                       "prompt": "How does hiring work in Japan?"}, env)
        self.assertIn("English", out["hookSpecificOutput"]["additionalContext"])
        self.assertEqual(self.run_hook("stop", {"session_id": "x1", "turn_id": "t1", "stop_hook_active": False,
                                                "last_assistant_message": "It takes two weeks."}, env), {})
        # one stray word: no extra turn, but the next turn gets the full rule
        out = self.run_hook("stop", {"session_id": "x1", "turn_id": "t1", "stop_hook_active": False,
                                                "last_assistant_message": "It takes 보통 two weeks."}, env)
        self.assertEqual(out["decision"], "block")   # one stray word is enough now
        self.assertIn("보통", out["reason"])
        out = self.run_hook("prompt", {"session_id": "x1", "turn_id": "t2", "prompt": "And for juniors?"}, env)
        self.assertIn("Do not mix Korean", out["hookSpecificOutput"]["additionalContext"])
        out = self.run_hook("prompt", {"session_id": "x1", "turn_id": "t3", "prompt": "And for seniors?"}, env)
        self.assertNotIn("Do not mix Korean", out["hookSpecificOutput"]["additionalContext"])
        # several leaked words: ask for a correction
        out = self.run_hook("stop", {"session_id": "x1", "turn_id": "t3", "stop_hook_active": False,
                                     "last_assistant_message": "It takes 보통 two weeks, 대략 그 정도 for 신입."}, env)
        self.assertEqual(out["decision"], "block")
        self.assertIn("보통", out["reason"])

    def test_claude_transcript_tool_output(self):
        env = {"CLAUDE_PLUGIN_DATA": self.data, "CLAUDE_CONFIG_DIR": self.home}
        tr = os.path.join(self.data, "t.jsonl")
        with open(tr, "w", encoding="utf-8") as fh:
            fh.write(json.dumps({"type": "user", "message": {"content": "덤프 결과 보여줘"}}, ensure_ascii=False) + "\n")
            fh.write(json.dumps({"type": "user", "message": {"content": [{"type": "tool_result",
                     "content": "Access is denied by the kernel debugger."}]}}) + "\n")
        self.run_hook("prompt", {"session_id": "c3", "prompt": "덤프 결과 보여줘"}, env)
        out = self.run_hook("stop", {"session_id": "c3", "stop_hook_active": False, "transcript_path": tr,
                                     "last_assistant_message": "결과는 \"Access is denied by the kernel debugger.\" 입니다."}, env)
        self.assertIsNone(out)

    def test_claude_whole_answer_feedback(self):
        env = {"CLAUDE_PLUGIN_DATA": self.data, "CLAUDE_CONFIG_DIR": self.home}
        self.run_hook("prompt", {"session_id": "c4", "prompt": "추적 상태 확인해줘"}, env)
        self.run_hook("prompt", {"session_id": "c4", "prompt": WPR}, env)
        out = self.run_hook("stop", {"session_id": "c4", "stop_hook_active": False,
                                     "last_assistant_message": EN_ANSWER}, env)
        self.assertEqual(out["decision"], "block")
        self.assertIn("written in English", out["reason"])

    def _transcript(self, name, notes):
        """A Claude Code transcript: the prompt, then each progress note with its tool call and result."""
        tr = os.path.join(self.data, name)
        with open(tr, "w", encoding="utf-8") as fh:
            fh.write(json.dumps({"type": "user", "message": {"role": "user", "content": "근본적인 수정으로 고쳐줘"}},
                                ensure_ascii=False) + "\n")
            for i, note in enumerate(notes):
                fh.write(json.dumps({"type": "assistant", "message": {"role": "assistant", "content": [
                    {"type": "text", "text": note}]}}, ensure_ascii=False) + "\n")
                fh.write(json.dumps({"type": "assistant", "message": {"role": "assistant", "content": [
                    {"type": "tool_use", "id": "t%d" % i, "name": "Bash", "input": {"command": "cargo check"}}]}}) + "\n")
                fh.write(json.dumps({"type": "user", "message": {"role": "user", "content": [
                    {"type": "tool_result", "tool_use_id": "t%d" % i,
                     "content": "Finished dev profile. Compiling aiolm, checking the crate graph."}]}}) + "\n")
        return tr

    def test_claude_progress_note_drift(self):
        # mid-turn progress notes drifted into English after reading tool output
        env = {"CLAUDE_PLUGIN_DATA": self.data, "CLAUDE_CONFIG_DIR": self.home}
        self.run_hook("prompt", {"session_id": "n1", "prompt": "근본적인 수정으로 고쳐줘"}, env)
        tool = {"session_id": "n1", "hook_event_name": "PostToolUse", "tool_name": "Bash"}
        tr = self._transcript("n1.jsonl", ["백엔드 수정을 마쳤습니다. 컴파일을 확인합니다."])
        self.assertIsNone(self.run_hook("tool", dict(tool, transcript_path=tr), env))
        tr = self._transcript("n1.jsonl", ["백엔드 수정을 마쳤습니다. 컴파일을 확인합니다.",
                                           "No Python here, so I'll make the edits with the Edit tool instead."])
        out = self.run_hook("tool", dict(tool, transcript_path=tr), env)
        self.assertEqual(out["hookSpecificOutput"]["hookEventName"], "PostToolUse")
        self.assertIn("한국어가 아니었다", out["hookSpecificOutput"]["additionalContext"])
        # the same note is reported once, also when parallel tool calls each run the hook
        self.assertIsNone(self.run_hook("tool", dict(tool, transcript_path=tr), env))
        # the next turn gets the full rule
        out = self.run_hook("prompt", {"session_id": "n1", "prompt": "계속 진행해줘"}, env)
        self.assertIn("한국어", out["hookSpecificOutput"]["additionalContext"])

    def test_claude_progress_note_off(self):
        with open(os.path.join(self.home, "pure-language.json"), "w", encoding="utf-8") as fh:
            json.dump({"default_language": "ko", "tool_reminder": False}, fh)
        env = {"CLAUDE_PLUGIN_DATA": self.data, "CLAUDE_CONFIG_DIR": self.home}
        self.run_hook("prompt", {"session_id": "n2", "prompt": "근본적인 수정으로 고쳐줘"}, env)
        tr = self._transcript("n2.jsonl", ["Now I'll update the default-session status response."])
        self.assertIsNone(self.run_hook("tool", {"session_id": "n2", "transcript_path": tr}, env))

    def test_progress_note_from_earlier_turn_ignored(self):
        # the previous turn's English answer sits above the new prompt: not this turn's note
        env = {"CLAUDE_PLUGIN_DATA": self.data, "CLAUDE_CONFIG_DIR": self.home}
        tr = os.path.join(self.data, "n3.jsonl")
        with open(tr, "w", encoding="utf-8") as fh:
            fh.write(json.dumps({"type": "assistant", "message": {"role": "assistant", "content": [
                {"type": "text", "text": "Everything passes. Now I'll review the full change before reporting."}]}}) + "\n")
            fh.write(json.dumps({"type": "user", "message": {"role": "user", "content": "한국어로 말해"}},
                                ensure_ascii=False) + "\n")
        self.run_hook("prompt", {"session_id": "n3", "prompt": "한국어로 말해"}, env)
        self.assertIsNone(self.run_hook("tool", {"session_id": "n3", "transcript_path": tr}, env))

    def test_codex_progress_note_drift(self):
        env = {"PLUGIN_DATA": self.data, "CODEX_HOME": self.home, "PLUGIN_ROOT": ROOT}
        self.run_hook("prompt", {"session_id": "x9", "turn_id": "t1", "prompt": "근본적인 수정으로 고쳐줘"}, env)
        tr = os.path.join(self.data, "rollout.jsonl")
        with open(tr, "w", encoding="utf-8") as fh:
            fh.write(json.dumps({"type": "response_item", "payload": {"type": "message", "role": "user", "content": [
                {"type": "input_text", "text": "근본적인 수정으로 고쳐줘"}]}}, ensure_ascii=False) + "\n")
            fh.write(json.dumps({"type": "response_item", "payload": {"type": "message", "role": "assistant", "content": [
                {"type": "output_text", "text": "Now the preflight command takes the target session."}]}}) + "\n")
        out = self.run_hook("tool", {"session_id": "x9", "turn_id": "t1", "transcript_path": tr}, env)
        self.assertIn("한국어가 아니었다", out["hookSpecificOutput"]["additionalContext"])

    def _fake_claude(self, fail=False, delay=0, fail_on="", miscount=False):
        """A stand-in for `claude -p ... --output-format json --json-schema ...`: rewrites the
        numbered lines it reads and records its arguments and environment. ``delay``: seconds
        before answering; ``fail_on``: fail when the input holds this text; ``miscount``: answer
        a request of several lines with one line too few."""
        script = os.path.join(self.data, "fake_claude.py")
        with open(script, "w", encoding="utf-8") as fh:
            fh.write(
                "import json, os, re, sys, time\n"
                "args = sys.argv[1:]\n"
                # calls side by side append to one file: on Windows two appends at once can
                # land at the same offset, so each takes a lock first
                "log = %r\n"
                "for _ in range(500):\n"
                "    try:\n"
                "        lock = os.open(log + '.lock', os.O_CREAT | os.O_EXCL | os.O_WRONLY); break\n"
                "    except OSError:\n"      # Windows: PermissionError while the lock is being removed
                "        time.sleep(0.01)\n"
                "else:\n"
                "    lock = None\n"
                "try:\n"
                "    with open(log, 'a', encoding='utf-8') as fh:\n"
                "        fh.write(json.dumps({'args': args, 'nested': os.environ.get('PURE_LANGUAGE_NESTED')}) + '\\n')\n"
                "finally:\n"
                "    if lock is not None:\n"
                "        os.close(lock); os.remove(log + '.lock')\n"
                "if %r: sys.exit(1)\n"
                "raw = sys.stdin.buffer.read().decode('utf-8')\n"
                "time.sleep(%r)\n"
                "if %r and %r in raw: sys.exit(1)\n"
                "lines = [re.sub(r'^\\d+\\t', '', l) for l in raw.splitlines()]\n"
                "fix = {'clippy': 'Rust 정적 검사(`clippy`)', 'one week': '일주일', 'tricky한': '까다로운',"
                " 'Everything passes and the review is done.': '모두 통과했고 검토도 끝났습니다.'}\n"
                "out = []\n"
                "for l in lines:\n"
                "    for a, b in fix.items(): l = l.replace(a, b)\n"
                "    if not re.search('[\\uac00-\\ud7a3]', l): l = '모두 한국어로 옮긴 문장입니다.'\n"
                "    out.append(l)\n"
                "if %r and len(out) > 1: out = out[:-1]\n"
                "sys.stdout.buffer.write(json.dumps({'is_error': False, 'structured_output': {'lines': out}},"
                " ensure_ascii=False).encode('utf-8'))\n"
                % (os.path.join(self.data, "calls.jsonl"), fail, delay, fail_on, fail_on, miscount))
        if os.name == "nt":
            exe = os.path.join(self.data, "claude.bat")
            with open(exe, "w", encoding="utf-8") as fh:
                fh.write('@"%s" "%s" %%*\n' % (sys.executable, script))
        else:
            exe = os.path.join(self.data, "claude")
            with open(exe, "w", encoding="utf-8") as fh:
                fh.write('#!/bin/sh\nexec "%s" "%s" "$@"\n' % (sys.executable, script))
            os.chmod(exe, 0o755)
        return exe

    def _calls(self):
        try:
            with open(os.path.join(self.data, "calls.jsonl"), encoding="utf-8") as fh:
                return [json.loads(l) for l in fh]
        except OSError:
            return []

    def _display(self, session, delta, env, message="m1", index=0):
        return self.run_hook("display", {"session_id": session, "hook_event_name": "MessageDisplay",
                                         "prompt_id": "p1", "turn_id": "t1", "message_id": message,
                                         "index": index, "final": True, "delta": delta}, env)

    def test_claude_display_rewrites_in_place(self):
        # the leaked line is shown fixed: no second copy from a correction turn
        env = {"CLAUDE_PLUGIN_DATA": self.data, "CLAUDE_CONFIG_DIR": self.home,
               "CLAUDE_CODE_EXECPATH": self._fake_claude()}
        self.run_hook("prompt", {"session_id": "d1", "prompt_id": "p1", "prompt": "1, 2번 커밋하고 검사 돌려줘"}, env)
        self.assertIsNone(self._display("d1", "1·2번은 be5d659로 커밋했습니다.\n", env))
        self.assertEqual(self._calls(), [])     # clean lines never reach the model
        line = "이번에 바꾼 범위의 테스트, 타입 검사, 린트, clippy가 모두 통과했습니다.\n"
        out = self._display("d1", line, env, index=1)
        self.assertEqual(out["hookSpecificOutput"]["hookEventName"], "MessageDisplay")
        self.assertEqual(out["hookSpecificOutput"]["displayContent"],
                         "이번에 바꾼 범위의 테스트, 타입 검사, 린트, Rust 정적 검사(`clippy`)가 모두 통과했습니다.\n")
        call = self._calls()[0]
        self.assertEqual(call["nested"], "1")
        args = call["args"]
        self.assertEqual(args[args.index("--model") + 1], "haiku")
        self.assertEqual(args[args.index("--setting-sources") + 1], "")
        self.assertEqual(args[args.index("--tools") + 1], "")
        # Stop asks for no correction turn; the next turn gets the full rule
        out = self.run_hook("stop", {"session_id": "d1", "prompt_id": "p1", "stop_hook_active": False,
                                     "last_assistant_message": "1·2번은 커밋했습니다.\n" + line}, env)
        self.assertIsNone(out)
        out = self.run_hook("prompt", {"session_id": "d1", "prompt_id": "p2", "prompt": "3번도 진행해줘"}, env)
        self.assertIn("한국어", out["hookSpecificOutput"]["additionalContext"])

    def test_claude_display_code_block_across_batches(self):
        env = {"CLAUDE_PLUGIN_DATA": self.data, "CLAUDE_CONFIG_DIR": self.home,
               "CLAUDE_CODE_EXECPATH": self._fake_claude()}
        self.run_hook("prompt", {"session_id": "d2", "prompt_id": "p1", "prompt": "빌드 명령 알려줘"}, env)
        self.assertIsNone(self._display("d2", "다음 명령을 실행합니다.\n```sh\n", env))
        self.assertIsNone(self._display("d2", "cargo clippy --all-targets -- -D warnings\nnpm run lint\n", env, index=1))
        self.assertIsNone(self._display("d2", "```\n", env, index=2))
        out = self._display("d2", "보통 one week 걸립니다.\n", env, index=3)
        self.assertEqual(out["hookSpecificOutput"]["displayContent"], "보통 일주일 걸립니다.\n")
        # a new message starts outside any code block
        self.assertIsNone(self._display("d2", "```py\n", env, message="m2"))
        out = self._display("d2", "보통 one week 걸립니다.\n", env, message="m3")
        self.assertEqual(out["hookSpecificOutput"]["displayContent"], "보통 일주일 걸립니다.\n")

    def test_claude_display_model_failure_falls_back(self):
        env = {"CLAUDE_PLUGIN_DATA": self.data, "CLAUDE_CONFIG_DIR": self.home,
               "CLAUDE_CODE_EXECPATH": self._fake_claude(fail=True)}
        self.run_hook("prompt", {"session_id": "d3", "prompt_id": "p1", "prompt": "연봉 협상 알려줘"}, env)
        out = self._display("d3", "보통 中小企業 기준이며 salary 협의가 있습니다.\n", env)
        # word tables still fix what they can
        self.assertEqual(out["hookSpecificOutput"]["displayContent"], "보통 중소기업 기준이며 연봉 협의가 있습니다.\n")
        # after two failures in a row the model is not asked for a while
        self._display("d3", "보통 tricky한 부분이 있습니다.\n", env, index=1)
        n = len(self._calls())
        self._display("d3", "보통 one week 걸립니다.\n", env, index=2)
        self.assertEqual(len(self._calls()), n)
        # nothing is left pending: Stop does not wait and asks for no correction
        t = time.time()
        self.assertIsNone(self.run_hook("stop", {"session_id": "d3", "prompt_id": "p1", "stop_hook_active": False,
                                                 "last_assistant_message": "보통 tricky한 부분이 있습니다."}, env))
        self.assertLess(time.time() - t, 10)

    EN_REPLY = ("Everything passes and the review is done.\n"
                "Next I will run the frontend tests and report back.\n")

    def test_claude_display_whole_reply_in_another_language(self):
        env = {"CLAUDE_PLUGIN_DATA": self.data, "CLAUDE_CONFIG_DIR": self.home,
               "CLAUDE_CODE_EXECPATH": self._fake_claude()}
        self.run_hook("prompt", {"session_id": "d6", "prompt_id": "p1", "prompt": "검토 결과 알려줘"}, env)
        out = self._display("d6", self.EN_REPLY, env)
        self.assertEqual(out["hookSpecificOutput"]["displayContent"],
                         "모두 통과했고 검토도 끝났습니다.\n모두 한국어로 옮긴 문장입니다.\n")
        # a short line of the same message, alone too short to tell, is translated too
        out = self._display("d6", "All done.\n", env, index=1)
        self.assertEqual(out["hookSpecificOutput"]["displayContent"], "모두 한국어로 옮긴 문장입니다.\n")
        self.assertIsNone(self.run_hook("stop", {"session_id": "d6", "prompt_id": "p1", "stop_hook_active": False,
                                                 "last_assistant_message": self.EN_REPLY + "All done."}, env))

    def test_claude_display_whole_reply_left_untranslated_is_asked_once(self):
        env = {"CLAUDE_PLUGIN_DATA": self.data, "CLAUDE_CONFIG_DIR": self.home,
               "CLAUDE_CODE_EXECPATH": self._fake_claude(fail=True)}
        self.run_hook("prompt", {"session_id": "d7", "prompt_id": "p1", "prompt": "검토 결과 알려줘"}, env)
        self.assertIsNone(self._display("d7", self.EN_REPLY, env))
        out = self.run_hook("stop", {"session_id": "d7", "prompt_id": "p1", "stop_hook_active": False,
                                     "last_assistant_message": self.EN_REPLY}, env)
        self.assertEqual(out["decision"], "block")
        # only the lines shown untranslated are asked for, not the whole reply again
        self.assertIn("Write only these lines again", out["reason"])
        self.assertIn("- Everything passes and the review is done.", out["reason"])
        self.assertIn("- Next I will run the frontend tests and report back.", out["reason"])
        # a later turn the display step handled is not affected by the earlier failure
        self.run_hook("prompt", {"session_id": "d7", "prompt_id": "p2", "prompt": "다시 알려줘"}, env)
        self.assertIsNone(self.run_hook("stop", {"session_id": "d7", "prompt_id": "p2", "stop_hook_active": False,
                                                 "last_assistant_message": "보통 tricky한 부분이 있습니다."}, env))

    def test_display_stop_asks_only_for_the_lines_left_untranslated(self):
        env = {"CLAUDE_PLUGIN_DATA": self.data, "CLAUDE_CONFIG_DIR": self.home,
               "CLAUDE_CODE_EXECPATH": self._fake_claude(fail_on="frontend")}
        self.run_hook("prompt", {"session_id": "u1", "prompt_id": "p1", "prompt": "검토 결과 알려줘"}, env)
        lines = self.EN_REPLY.splitlines(True)
        out = self._display("u1", lines[0], env)
        self.assertEqual(out["hookSpecificOutput"]["displayContent"], "모두 통과했고 검토도 끝났습니다.\n")
        self.assertIsNone(self._display("u1", lines[1], env, index=1))
        out = self.run_hook("stop", {"session_id": "u1", "prompt_id": "p1", "stop_hook_active": False,
                                     "last_assistant_message": self.EN_REPLY}, env)
        self.assertEqual(out["decision"], "block")
        self.assertIn("- Next I will run the frontend tests and report back.", out["reason"])
        self.assertNotIn("Everything passes", out["reason"])
        self.assertNotIn("Repeat the same reply", out["reason"])

    def test_display_untranslated_progress_note_does_not_ask_for_the_answer(self):
        env = {"CLAUDE_PLUGIN_DATA": self.data, "CLAUDE_CONFIG_DIR": self.home,
               "CLAUDE_CODE_EXECPATH": self._fake_claude(fail_on="frontend")}
        self.run_hook("prompt", {"session_id": "u2", "prompt_id": "p1", "prompt": "검토 결과 알려줘"}, env)
        # a progress note early in the turn stays untranslated
        note = "Next I will run the frontend tests and report back.\nThen I will read the logs carefully.\n"
        self.assertIsNone(self._display("u2", note, env, message="note"))
        # the answer itself is shown translated: nothing is asked again
        answer = "Everything passes and the review is done.\nAll checks are green and nothing is left.\n"
        out = self._display("u2", answer, env, message="answer")
        self.assertIn("모두 통과했고", out["hookSpecificOutput"]["displayContent"])
        self.assertIsNone(self.run_hook("stop", {"session_id": "u2", "prompt_id": "p1", "stop_hook_active": False,
                                                 "last_assistant_message": answer}, env))

    def test_display_miscounted_reply_is_sent_again_line_by_line(self):
        env = {"CLAUDE_PLUGIN_DATA": self.data, "CLAUDE_CONFIG_DIR": self.home,
               "CLAUDE_CODE_EXECPATH": self._fake_claude(miscount=True)}
        self.run_hook("prompt", {"session_id": "u3", "prompt_id": "p1", "prompt": "검토 결과 알려줘"}, env)
        out = self._display("u3", self.EN_REPLY, env)
        self.assertEqual(out["hookSpecificOutput"]["displayContent"],
                         "모두 통과했고 검토도 끝났습니다.\n모두 한국어로 옮긴 문장입니다.\n")
        self.assertEqual(len(self._calls()), 3)      # the batch, then its two lines one by one
        self.assertIsNone(self.run_hook("stop", {"session_id": "u3", "prompt_id": "p1", "stop_hook_active": False,
                                                 "last_assistant_message": self.EN_REPLY}, env))

    def test_stop_waits_for_every_batch_still_rewriting(self):
        env = {"CLAUDE_PLUGIN_DATA": self.data, "CLAUDE_CONFIG_DIR": self.home,
               "CLAUDE_CODE_EXECPATH": self._fake_claude()}
        self.run_hook("prompt", {"session_id": "u4", "prompt_id": "p1", "prompt": "검토 결과 알려줘"}, env)
        self._display("u4", "검토를 마쳤습니다.\n", env)
        key = hashlib.sha1(b"u4").hexdigest()[:16]
        stop = {"session_id": "u4", "prompt_id": "p1", "stop_hook_active": False,
                "last_assistant_message": "보통 tricky한 부분이 있습니다."}
        # two batches running side by side: Stop waits until the last one is done
        marks = [os.path.join(self.data, "pending-%s-1-%d" % (key, k)) for k in (1, 2)]
        for m in marks:
            open(m, "w").close()
        threading.Timer(0.5, os.remove, (marks[0],)).start()
        threading.Timer(1.5, os.remove, (marks[1],)).start()
        t = time.time()
        self.run_hook("stop", stop, env)
        self.assertGreaterEqual(time.time() - t, 1.4)
        # a marker left by a stopped process is not waited for
        open(marks[0], "w").close()
        os.utime(marks[0], (time.time() - 120, time.time() - 120))
        t = time.time()
        self.run_hook("stop", stop, env)
        self.assertLess(time.time() - t, 5)

    def test_claude_hooks_are_not_codex(self):
        # Claude Code's MessageDisplay sends turn_id too; settings must still come from ~/.claude
        env = {"CLAUDE_PLUGIN_DATA": self.data, "CLAUDE_CONFIG_DIR": self.home, "CODEX_HOME": self.data,
               "CLAUDE_CODE_EXECPATH": self._fake_claude()}
        self.run_hook("prompt", {"session_id": "d4", "prompt_id": "p1", "prompt": "응"}, env)   # default_language ko
        out = self._display("d4", "보통 one week 걸립니다.\n", env)
        self.assertEqual(out["hookSpecificOutput"]["displayContent"], "보통 일주일 걸립니다.\n")

    def test_nested_rewrite_session_is_left_alone(self):
        env = {"CLAUDE_PLUGIN_DATA": self.data, "CLAUDE_CONFIG_DIR": self.home, "PURE_LANGUAGE_NESTED": "1"}
        self.assertIsNone(self.run_hook("prompt", {"session_id": "d5", "prompt": "면접은 몇 번 하나요?"}, env))

    def test_sticky_across_processes(self):
        env = {"CLAUDE_PLUGIN_DATA": self.data, "CLAUDE_CONFIG_DIR": self.home}
        self.run_hook("prompt", {"session_id": "c2", "prompt": "앞으로는 영어로 대답해줘"}, env)
        out = self.run_hook("prompt", {"session_id": "c2", "prompt": "연봉 협상 팁 알려줘"}, env)
        self.assertIn("English", out["hookSpecificOutput"]["additionalContext"])

    def test_session_start_names_the_drift_moments(self):
        env = {"CLAUDE_PLUGIN_DATA": self.data, "CLAUDE_CONFIG_DIR": self.home}
        # a new session: default_language "ko" set by the user
        out = self.run_hook("session", {"session_id": "ss1", "source": "startup", "hook_event_name": "SessionStart"}, env)
        ctx = out["hookSpecificOutput"]
        self.assertEqual(ctx["hookEventName"], "SessionStart")
        self.assertIn("이 세션의 답변 언어는 한국어다", ctx["additionalContext"])
        self.assertIn("도구 출력", ctx["additionalContext"])
        self.assertIn("커밋 메시지", ctx["additionalContext"])
        # a resumed session keeps the language it last used
        self.run_hook("prompt", {"session_id": "ss2", "prompt": "このエラーの原因を詳しく教えてください。"}, env)
        out = self.run_hook("session", {"session_id": "ss2", "source": "resume"}, env)
        self.assertIn("日本語", out["hookSpecificOutput"]["additionalContext"])
        # no default set and nothing known yet: no language is named
        with open(os.path.join(self.home, "pure-language.json"), "w", encoding="utf-8") as fh:
            json.dump({}, fh)
        out = self.run_hook("session", {"session_id": "ss3", "source": "startup"}, env)
        self.assertEqual(out["hookSpecificOutput"]["additionalContext"], E.session_note(None))
        self.assertNotIn("English", out["hookSpecificOutput"]["additionalContext"])

    def test_session_note_texts(self):
        self.assertIn("한국어", E.session_note("ko"))
        self.assertIn("in French", E.session_note("fr"))
        self.assertIn("[Output rule] line", E.session_note(None))

    def _english_batch(self, n=12):
        return "".join("Line %d of this reply is written in English for the test.\n" % i for i in range(1, n + 1))

    def test_display_whole_reply_chunks_run_side_by_side(self):
        env = {"CLAUDE_PLUGIN_DATA": self.data, "CLAUDE_CONFIG_DIR": self.home,
               "CLAUDE_CODE_EXECPATH": self._fake_claude(delay=2)}
        self.run_hook("prompt", {"session_id": "pc", "prompt_id": "p1", "prompt": "결과를 정리해줘"}, env)
        t0 = time.time()
        out = self._display("pc", self._english_batch(), env)
        took = time.time() - t0
        shown = out["hookSpecificOutput"]["displayContent"].splitlines()
        self.assertEqual(shown, ["모두 한국어로 옮긴 문장입니다."] * 12)
        self.assertEqual(len(self._calls()), 3)          # 12 lines: three calls of four
        self.assertLess(took, 5.5)                        # one after another would take 6 s or more

    def test_display_keeps_the_chunks_that_answered(self):
        with open(os.path.join(self.home, "pure-language.json"), "w", encoding="utf-8") as fh:
            json.dump({"default_language": "ko", "log": True}, fh)
        env = {"CLAUDE_PLUGIN_DATA": self.data, "CLAUDE_CONFIG_DIR": self.home,
               "CLAUDE_CODE_EXECPATH": self._fake_claude(fail_on="Line 5 ")}
        self.run_hook("prompt", {"session_id": "pk", "prompt_id": "p1", "prompt": "결과를 정리해줘"}, env)
        batch = self._english_batch()
        shown = self._display("pk", batch, env)["hookSpecificOutput"]["displayContent"].splitlines()
        orig = batch.splitlines()
        self.assertEqual(shown[:4] + shown[8:], ["모두 한국어로 옮긴 문장입니다."] * 8)
        self.assertEqual(shown[4:8], orig[4:8])           # the chunk that failed stays as written
        with open(os.path.join(self.home, "pure-language.log"), encoding="utf-8") as fh:
            self.assertIn("rewrite-failed\t1/3", fh.read())
        name = "display-%s.json" % hashlib.sha1(b"pk").hexdigest()[:16]
        with open(os.path.join(self.data, name), encoding="utf-8") as fh:
            self.assertEqual(json.load(fh).get("fails"), 0)   # one chunk failing is not a failed rewrite

    def test_chunks(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("pl_run_chunks", os.path.join(ROOT, "hooks", "run.py"))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        self.assertEqual([len(c) for c in mod._chunks(list("abc"))], [3])
        self.assertEqual([len(c) for c in mod._chunks(list("abcd"))], [4])
        self.assertEqual([len(c) for c in mod._chunks(list(range(12)))], [4, 4, 4])
        self.assertEqual([len(c) for c in mod._chunks(list(range(60)))], [10] * 6)
        self.assertEqual(sum(mod._chunks(list(range(31))), []), list(range(31)))

    def test_display_batch_is_fixed_while_its_state_is_held_open(self):
        # Claude Code runs the display hook of the next batch while one is still rewriting.
        # On Windows a save fails while another process has the state file open; the batch
        # must still be shown fixed (it used to be shown as written).
        env = {"CLAUDE_PLUGIN_DATA": self.data, "CLAUDE_CONFIG_DIR": self.home,
               "CLAUDE_CODE_EXECPATH": self._fake_claude()}
        self.run_hook("prompt", {"session_id": "lk", "prompt_id": "p1", "prompt": "검토 결과 알려줘"}, env)
        self.assertIsNone(self._display("lk", "검토를 마쳤습니다.\n", env))
        name = "display-%s.json" % hashlib.sha1(b"lk").hexdigest()[:16]
        with open(os.path.join(self.data, name), encoding="utf-8"):     # another hook reading it
            out = self._display("lk", "보통 one week 걸립니다.\n", env, index=1)
        self.assertEqual(out["hookSpecificOutput"]["displayContent"], "보통 일주일 걸립니다.\n")
        self.assertEqual([f for f in os.listdir(self.data) if f.endswith(".tmp")], [])

    def test_display_rewrites_foreign_sentence_and_exempts_tool_quote(self):
        env = {"CLAUDE_PLUGIN_DATA": self.data, "CLAUDE_CONFIG_DIR": self.home,
               "CLAUDE_CODE_EXECPATH": self._fake_claude()}
        self.run_hook("prompt", {"session_id": "df", "prompt_id": "p1", "prompt": "검토 결과 알려줘"}, env)
        # First Korean batch keeps ds["acc"] predominantly Korean
        self.assertIsNone(self._display("df", "검토 결과입니다. 확인을 마쳤습니다.\n", env))
        # Standalone 12-39 letter English sentence delta triggers rewrite instead of early exit
        out = self._display("df", "Everything passes and the review is done.\n", env, index=1)
        self.assertEqual(out["hookSpecificOutput"]["displayContent"], "모두 통과했고 검토도 끝났습니다.\n")
        # Verbatim tool quote of a foreign sentence is left untouched
        tr = os.path.join(self.data, "df.jsonl")
        with open(tr, "w", encoding="utf-8") as fh:
            fh.write(json.dumps({"type": "user", "message": {"role": "user", "content": "검토 결과 알려줘"}}, ensure_ascii=False) + "\n")
            fh.write(json.dumps({"type": "user", "message": {"role": "user", "content": [
                {"type": "tool_result", "content": "The build passed with no errors."}]}}) + "\n")
        n_calls = len(self._calls())
        qout = self.run_hook("display", {
            "session_id": "df", "hook_event_name": "MessageDisplay",
            "prompt_id": "p1", "turn_id": "t1", "message_id": "m1",
            "index": 2, "final": True, "delta": "The build passed with no errors.\n",
            "transcript_path": tr,
        }, env)
        self.assertIsNone(qout)
        self.assertEqual(len(self._calls()), n_calls)

    def test_display_concurrent_batches_preserve_latest_fence(self):
        env = {"CLAUDE_PLUGIN_DATA": self.data, "CLAUDE_CONFIG_DIR": self.home,
               "CLAUDE_CODE_EXECPATH": self._fake_claude(delay=1.2)}
        self.run_hook("prompt", {"session_id": "cc", "prompt_id": "p1", "prompt": "결과 알려줘"}, env)
        p1_out = {}

        def run_slow():
            p1_out["res"] = self._display("cc", "보통 one week 걸립니다.\n", env, index=0)

        th = threading.Thread(target=run_slow)
        th.start()
        time.sleep(0.35)
        # Batch 2 runs while Batch 1 is still rewriting and opens a code fence
        self.assertIsNone(self._display("cc", "```python\nx = 1\n", env, index=1))
        th.join(timeout=15)
        self.assertEqual(p1_out["res"]["hookSpecificOutput"]["displayContent"], "보통 일주일 걸립니다.\n")
        name = "display-%s.json" % hashlib.sha1(b"cc").hexdigest()[:16]
        with open(os.path.join(self.data, name), encoding="utf-8") as fh:
            ds = json.load(fh)
        self.assertEqual(ds.get("fence"), "```")
        self.assertIn("x = 1", ds.get("acc", ""))
        self.assertEqual(ds.get("fails"), 0)
        # Batch 3 inside the open fence stays code
        self.assertIsNone(self._display("cc", "check = True\n```\n", env, index=2))

    def test_save_prunes_old_unfixed_and_pending_files(self):
        env = {"CLAUDE_PLUGIN_DATA": self.data, "CLAUDE_CONFIG_DIR": self.home}
        old = time.time() - 8 * 86400
        old_unfixed = os.path.join(self.data, "unfixed-old.jsonl")
        old_pending = os.path.join(self.data, "pending-old-1-1")
        fresh_pending = os.path.join(self.data, "pending-fresh-1-1")
        for p in (old_unfixed, old_pending, fresh_pending):
            open(p, "w").close()
        os.utime(old_unfixed, (old, old))
        os.utime(old_pending, (old, old))
        self.run_hook("prompt", {"session_id": "pr1", "prompt": "확인해줘"}, env)
        self.assertFalse(os.path.exists(old_unfixed))
        self.assertFalse(os.path.exists(old_pending))
        self.assertTrue(os.path.exists(fresh_pending))

    def test_short_prompt_ok_ignores_assistant_tokens_and_tool_results(self):
        env = {"CLAUDE_PLUGIN_DATA": self.data, "CLAUDE_CONFIG_DIR": self.home}
        self.run_hook("prompt", {"session_id": "ok1", "prompt": "ok"}, env)
        tr = os.path.join(self.data, "ok1.jsonl")
        with open(tr, "w", encoding="utf-8") as fh:
            fh.write(json.dumps({"type": "user", "message": {"role": "user", "content": "ok"}}) + "\n")
            fh.write(json.dumps({"type": "assistant", "message": {"role": "assistant",
                                "content": [{"type": "text", "text": "Let me inspect the kernel output now."}],
                                "usage": {"output_tokens": 42}}}) + "\n")
            fh.write(json.dumps({"type": "user", "message": {"role": "user", "content": [
                {"type": "tool_result", "content": "Access is denied by the kernel debugger."},
                {"type": "tool_result", "content": "status: ok"},
            ]}}) + "\n")
        tool_out = self.run_hook("tool", {"session_id": "ok1", "transcript_path": tr}, env)
        self.assertIn("한국어가 아니었다", tool_out["hookSpecificOutput"]["additionalContext"])
        stop_out = self.run_hook("stop", {"session_id": "ok1", "stop_hook_active": False, "transcript_path": tr,
                                          "last_assistant_message": '결과는 "Access is denied by the kernel debugger." 입니다.'}, env)
        self.assertIsNone(stop_out)


class SentenceEndWords(unittest.TestCase):
    def test_word_before_period_is_checked(self):
        text, hits = E.clean("결과를 확인했습니다 legally.", set(), set(), rewrite=False, target="ko")
        self.assertIn("legally", [h[1] for h in hits])

    def test_file_names_still_skipped(self):
        text, hits = E.clean("설정은 legally.txt 파일과 notes.md에 있습니다.", set(), set(), rewrite=False, target="ko")
        self.assertEqual(hits, [])


class ModelFirst(unittest.TestCase):
    """With a rewriter every leaking line goes to the model; rules are the fallback."""

    def test_fixable_word_goes_to_model(self):
        seen = []
        def rw(lines, *a):
            seen.extend(lines)
            return ["보통 서류 전형을 거칩니다."]
        text, hits = E.clean("보통 書類選考를 거칩니다.", set(), set(), target="ko", rewriter=rw)
        self.assertEqual(seen, ["보통 書類選考를 거칩니다."])
        self.assertEqual(text, "보통 서류 전형을 거칩니다.")

    def test_rules_are_fallback(self):
        def rw(lines, *a):
            raise RuntimeError("offline")
        text, _ = E.clean("오늘 schedule을 정했습니다.", set(), set(), target="ko", rewriter=rw)
        self.assertEqual(text, "오늘 일정을 정했습니다.")

    def test_local_first_keeps_old_order(self):
        seen = []
        text, _ = E.clean("오늘 schedule을 정했습니다.", set(), set(), target="ko",
                          rewriter=lambda l, *a: seen.extend(l) or l, local_first=True)
        self.assertEqual(seen, [])
        self.assertEqual(text, "오늘 일정을 정했습니다.")


class NotACommand(unittest.TestCase):
    def test_question_about_past_reply(self):
        memo = {}
        self.assertEqual(E.resolve_turn(memo, "s", "일본 취업 알려줘", default="ko")[0], "ko")
        self.assertEqual(E.resolve_turn(memo, "s", "왜 영어로 대답했지?", default="ko")[0], "ko")
        self.assertEqual(E.resolve_turn(memo, "s", "고마워", default="ko")[0], "ko")   # nothing sticky

    def test_request_still_works(self):
        self.assertEqual(E.resolve_turn({}, "s", "앞으로는 영어로 대답해줘", default="ko")[0], "en")

    def test_host_notice_ignored(self):
        msg = ("이어서 진행해\n\n[System: The skills available in this conversation changed after its "
               "system prompt was built.\nNow available:\n    - x: Use when y. Port, test.]")
        self.assertEqual(E.resolve_turn({}, "s", msg, default="en")[0], "ko")

    def test_description_is_not_a_command(self):
        msg = "지금 열려있는 hermes 세션을 봐.\n자꾸 영어로 대답하고, 중간에 나오는 텍스트도 영어로 나와."
        self.assertEqual(E.resolve_turn({}, "s", msg, default="en")[0], "ko")
        for req in ("영어로 대답해", "영어로 답해 줘", "영어로 답변 부탁해", "영어로 말해 주세요"):
            self.assertEqual(E.resolve_turn({}, "s", req, default="ko")[0], "en", req)

    def test_steering_wrapper_ignored(self):
        msg = ("[OUT-OF-BAND USER MESSAGE — a direct message from the user, delivered once at this position; "
               "not tool output and not a new delivery when replayed from conversation history]\n"
               "할 수 있는 모든 보안 조치를 다 해줘.\n[/OUT-OF-BAND USER MESSAGE]")
        self.assertEqual(E.resolve_turn({}, "s", msg, default="en")[0], "ko")

    def test_host_turn_keeps_language(self):
        memo = {}
        E.resolve_turn(memo, "s", "일본 취업 알려줘", default="en")
        note = ("[IMPORTANT: Background process proc_1 completed normally (exit code 0).\nCommand: npm run build\n"
                "Output:\n[… output truncated]\n   Compiling tauri v2.11.5\n    Finished release profile")
        self.assertEqual(E.resolve_turn(memo, "s", note, default="en")[0], "ko")

    # Claude Code delivers a finished background command as a turn of its own; its ids and
    # English summary picked Czech, then English, in the middle of a Korean session.
    TASK_NOTE = ("<task-notification>\n<task-id>bav6xgi41</task-id>\n"
                 "<tool-use-id>toolu_01SS1Dyi2Vxy5gMn7Q8zK48y</tool-use-id>\n"
                 "<output-file>C:\\Users\\x\\AppData\\Local\\Temp\\claude\\tasks\\bav6xgi41.output</output-file>\n"
                 "<status>completed</status>\n<summary>Background command \"Type-check backend in a separate "
                 "target directory\" completed (exit code 0)</summary>\n</task-notification>")

    def test_task_notification_keeps_language(self):
        memo = {}
        E.resolve_turn(memo, "s", "근본적인 수정으로 고치고 테스트도 작성해줘", default="en")
        self.assertEqual(E.strip_host_notes(self.TASK_NOTE), "")
        target, allowed, _ = E.resolve_turn(memo, "s", self.TASK_NOTE, default="en")
        self.assertEqual((target, allowed), ("ko", frozenset({"ko"})))
        self.assertEqual(E.strip_host_notes("이어서 해줘\n" + self.TASK_NOTE), "이어서 해줘")

    # Orca types its own notice into the terminal as a prompt; it set English five times in
    # one Korean session, and Stop then asked for the Korean answer again in English.
    ORCA_NOTE = ("\nYou have 1 orchestration message. Run `orca orchestration check --run run_ec6fcb6bc2d8 "
                 "--terminal term_92d4a778-55e6-4d4d-b688-e76b6dc5d54a`.")

    def test_orca_notice_keeps_language(self):
        memo = {}
        E.resolve_turn(memo, "s", "실제 앱에서 확인해줘.", default="en")
        self.assertEqual(E.strip_host_notes(self.ORCA_NOTE), "")
        target, allowed, _ = E.resolve_turn(memo, "s", self.ORCA_NOTE, default="en")
        self.assertEqual((target, allowed), ("ko", frozenset({"ko"})))
        self.assertEqual(E.strip_host_notes("결과 정리해줘" + self.ORCA_NOTE), "결과 정리해줘")
        # the user's own English sentence about it is still theirs
        self.assertEqual(E.strip_host_notes("You have 1 orchestration message, what is it?"),
                         "You have 1 orchestration message, what is it?")

    # A Korean-target answer that drifted into English but quotes Korean UI text: only the
    # first (mixed) sentence was sent; the whole-English sentences after it stayed as written.
    DRIFTED = ("- **Two notifications.** In scenario 2, two notifications appeared: \"확인이 필요한 문제가 있습니다\". "
               "The settings-save error and the API server screen's own error both land in the list. "
               "My change did not add the second one.")

    def test_sentence_wholly_in_another_language_is_sent(self):
        sent = []

        def rw(lines, *a):
            sent.extend(lines)
            return ["모두 한국어로 옮긴 문장입니다." if l.startswith(("The ", "My ")) else l for l in lines]
        E._REWRITE_CACHE.clear()
        out, _ = E.clean(self.DRIFTED, target="ko", allowed=frozenset({"ko"}), rewriter=rw, retry_within=20)
        self.assertIn("The settings-save error and the API server screen's own error both land in the list.", sent)
        self.assertIn("My change did not add the second one.", sent)
        self.assertNotIn("settings-save", out)
        self.assertNotIn("My change", out)
        # quoted word for word from this turn's tool output: left alone
        E._REWRITE_CACHE.clear()
        sent.clear()
        E.clean("결과입니다.\nThe settings-save error and the API server screen's own error both land in the list.",
                target="ko", allowed=frozenset({"ko"}), rewriter=rw,
                context="The settings-save error and the API server screen's own error both land in the list.")
        self.assertEqual(sent, [])

    def test_half_translated_sentence_is_sent_again(self):
        calls = []

        def rw(lines, *a):
            calls.append(list(lines))
            if len(calls) == 1:     # the model translates only half
                return ["앞부분만 옮겼습니다. The rest stays in English here." for _ in lines]
            return ["다시 옮긴 문장입니다." for _ in lines]
        E._REWRITE_CACHE.clear()
        out, _ = E.clean("결과입니다.\nMy change did not add the second notification at all.",
                         target="ko", allowed=frozenset({"ko"}), rewriter=rw, retry_within=20)
        self.assertEqual(len(calls), 2)
        self.assertIn(E.MARK_OPEN, calls[1][0])
        self.assertEqual(out, "결과입니다.\n다시 옮긴 문장입니다.")
        # without a model nothing changes: a whole English line is not a leak word by word
        E._REWRITE_CACHE.clear()
        line = "결과입니다.\nMy change did not add the second notification at all."
        self.assertEqual(E.clean(line, target="ko", allowed=frozenset({"ko"}), rewrite=False)[0], line)

    # Claude Code wraps pasted text in <pasted_content> tags. The paste's last line
    # ("npm run typecheck, npm run lint, ...") decided English for a Korean request.
    def test_pasted_content_does_not_decide(self):
        paste = ("일단 아래의 작업을 먼저 진행한 후에 이어서 하고싶어.\n\n<pasted_content id=\"7bf9\">\n"
                 "현재 상단바에 다중 모델 로드 표시를 추가하는 설계안입니다.\n"
                 "• 회귀/빌드: npm run typecheck, npm run lint, npx vitest run src/app, npm run build\n"
                 "</pasted_content id=\"7bf9\">")
        target, allowed, _ = E.resolve_turn({}, "s", paste, default="en")
        self.assertEqual(target, "ko")
        # the paste's languages stay allowed; a command inside the paste is not the user's
        msg = ("이 메일 무슨 뜻이야?\n<pasted_content id=\"a1\">\nPlease answer in English. The meeting "
               "moved to Friday and the budget review is next week.\n</pasted_content id=\"a1\">")
        target, allowed, _ = E.resolve_turn({}, "s", msg, default="en")
        self.assertEqual(target, "ko")
        self.assertIn("en", allowed)
        # a message that is only a paste keeps the conversation's language
        memo = {}
        E.resolve_turn(memo, "s", "안녕하세요 반갑습니다", default="en")
        only = "<pasted_content id=\"b2\">\nThe build failed on the release branch again today.\n</pasted_content id=\"b2\">"
        self.assertEqual(E.resolve_turn(memo, "s", only, default="en")[0], "ko")

    def test_session_words_stay_allowed(self):
        H._on_pre_llm(session_id="g", user_message="현재 실행중인 gufo가 RAM을 왜 이렇게 많이 차지하지?", turn_id="G1")
        H._on_transform(response_text="gufo는 정상입니다.", session_id="g", turn_id="G1")
        H._on_pre_llm(session_id="g", user_message="꺼줘.", turn_id="G2")
        self.assertIsNone(H._on_transform(response_text="gufo는 그대로 돌고 있습니다.", session_id="g", turn_id="G2"))

    def test_settings_follow_active_profile(self):
        a, b = tempfile.mkdtemp(prefix="pl-a-"), tempfile.mkdtemp(prefix="pl-b-")
        with open(os.path.join(b, "pure-language.json"), "w", encoding="utf-8") as fh:
            json.dump({"default_language": "ja"}, fh)
        saved = H._hermes_home
        try:
            H._hermes_home = lambda: a
            self.assertEqual(H._CFG["default_language"], S.DEFAULTS["default_language"])
            H._hermes_home = lambda: b
            self.assertEqual(H._CFG["default_language"], "ja")
        finally:
            H._hermes_home = saved

    def test_short_english_word_keeps_language(self):
        memo = {}
        E.resolve_turn(memo, "s", "한국어로 하라고", default="en")
        for word in ("continue", "ok", "go on", "yes please"):
            self.assertEqual(E.resolve_turn(memo, "s", word, default="en")[0], "ko", word)
        self.assertEqual(E.resolve_turn({}, "s", "continue", default="ko")[0], "ko")   # fresh process
        self.assertEqual(E.resolve_turn(memo, "s", "answer in English", default="ko")[0], "en")

    def test_own_rule_line_ignored(self):
        msg = "계속\n\n[Output rule] Write this entire answer in English only."
        self.assertEqual(E.resolve_turn({}, "s", msg, default="en")[0], "ko")

    def test_inline_code_stays_in_rewriter_line_and_spaces_survive(self):
        sent = []

        def rw(lines, *a):
            sent.extend(lines)
            return [l.replace("tricky한", "까다로운") for l in lines]

        line = "- `모두 지우기`는 커밋 `cf75bfb`의 tricky한 동작 때문에 `main`에서 안 보입니다."
        out, _ = E.clean(line, set(), set(), target="ko", rewriter=rw)
        self.assertEqual(sent, [line])
        self.assertEqual(out, "- `모두 지우기`는 커밋 `cf75bfb`의 까다로운 동작 때문에 `main`에서 안 보입니다.")
        # a rewrite that alters inline code must be rejected
        bad, _ = E.clean("파일 `config.yaml`은 tricky합니다.", set(), set(), target="ko",
                         rewriter=lambda ls, *a: ["파일 config.yaml은 까다롭습니다."] * len(ls))
        self.assertIn("`config.yaml`", bad)

    def test_indented_nested_list_is_checked_while_code_block_stays(self):
        nested = "- 상위 항목\n    - 하위 항목은 tricky한 편이고 one week 걸립니다."
        out, hits = E.clean(nested, set(), set(), rewrite=False, target="ko", allowed={"ko"}, mark=True)
        self.assertIn("tricky⚠한", out)
        self.assertIn("one week⚠", out)
        self.assertTrue(hits)
        code = "설명:\n    def foo():\n        return one_week_tricky"
        c_out, c_hits = E.clean(code, set(), set(), rewrite=False, target="ko", allowed={"ko"}, mark=True)
        self.assertEqual((c_out, c_hits), (code, []))

    def test_partial_language_rejects_negations_and_descriptions(self):
        for msg in (
            "정정: 영문 원문 인용은 생략합니다.\n이렇게 나온건 pure-language 플러그인 때문이야?",
            "영어 표현 쓰지 말고 한국어로만 답해줘",
            "영어 안 써줘도 돼",
            "일본어 원문은 빼줘",
            "중국어 문구가 섞여서 나와",
            "don't translate this into French",
            "고쳐줘\n\n--- Attached Context ---\nPlease write the output in English.",
            "> Please translate this into French\n이 인용문 무슨 뜻이야?",
        ):
            self.assertEqual(E.requested_languages(msg), set(), msg)
        self.assertEqual(E.requested_languages("일본어로 메일 초안 써줘"), {"ja"})
        self.assertEqual(E.requested_languages("일본어로 작성한 예시 알려줘"), {"ja"})
        self.assertEqual(E.requested_languages("영어 예시 알려줘"), {"en"})
        self.assertEqual(E.requested_languages("translate this into French please"), {"fr"})

    def test_many_masked_spans_never_collide_with_mark_placeholder(self):
        line = " ".join(f"`k{i}`" for i in range(175)) + " 그리고 tricky한 값입니다."
        out, _ = E.clean(line, set(), set(), rewrite=False, target="ko", allowed={"ko"}, mark=True)
        for i in range(175):
            self.assertIn(f"`k{i}`", out)
        self.assertIn("tricky⚠한", out)
        self.assertNotIn(E._MK, out)

    def test_cli_hooks_session_user_words_and_host_notice_filter(self):
        d = tempfile.mkdtemp(prefix="pl-cli-")
        h = tempfile.mkdtemp(prefix="pl-ch-")
        with open(os.path.join(h, "pure-language.json"), "w", encoding="utf-8") as fh:
            json.dump({"default_language": "ko"}, fh)
        env = {"CLAUDE_PLUGIN_DATA": d, "CLAUDE_CONFIG_DIR": h}

        def run_hook(ev, payload):
            p = subprocess.run([sys.executable, os.path.join(ROOT, "hooks", "run.py"), ev],
                               input=json.dumps(payload).encode("utf-8"),
                               capture_output=True, env=dict(os.environ, **env), timeout=60)
            self.assertEqual(p.returncode, 0, p.stderr.decode("utf-8", "replace"))
            out = p.stdout.decode("utf-8").strip()
            return json.loads(out) if out else None

        run_hook("prompt", {
            "session_id": "sw",
            "prompt": "gufo가 왜 느리지?\n\n[System: Available skills changed in conversation]",
        })
        run_hook("prompt", {"session_id": "sw", "prompt": "꺼줘."})
        # "gufo" from turn 1 stays allowed in turn 2
        self.assertIsNone(run_hook("stop", {"session_id": "sw", "stop_hook_active": False,
                                            "last_assistant_message": "gufo는 정상입니다."}))
        # host-notice word "available" must NOT become exempt
        res = run_hook("stop", {"session_id": "sw", "stop_hook_active": False,
                                "last_assistant_message": "지금 available한 상태입니다."})
        self.assertEqual(res["decision"], "block")
        self.assertIn("available", res["reason"])

    def test_hermes_tool_reminder_follows_dynamic_profile_setting(self):
        H._on_pre_llm(session_id="tr", user_message="상태 확인해줘", turn_id="TR1")
        self.assertIn("[출력 규칙]", H._on_tool_result(result="ok", session_id="tr", turn_id="TR1"))
        H._CFG["tool_reminder"] = False
        try:
            self.assertIsNone(H._on_tool_result(result="ok", session_id="tr", turn_id="TR1"))
            self.assertIsNone(H._on_interim(text="Checking the status now please wait.", session_id="tr", turn_id="TR1"))
            self.assertIsNone(H._on_llm_request(request={"messages": [{"role": "assistant", "content": "Checking status now.", "tool_calls": [{"id": "1"}]}]}, session_id="tr", turn_id="TR1"))
        finally:
            H._CFG._override.pop("tool_reminder", None)


class Regressions2(unittest.TestCase):
    def test_crlf_and_nested_fences(self):
        crlf = "```python\r\nx = 1\r\n```\r\n여기서 check 합니다."
        out, hits = E.clean(crlf, rewrite=False, target="ko")
        self.assertEqual(out, "```python\r\nx = 1\r\n```\r\n여기서 확인 합니다.")
        self.assertEqual(len(hits), 1)
        self.assertEqual(
            E.strip_host_notes("한국어로 답해 줘\r\n\r\n[System: Notice\r\n- item]\r\n\r\n--- Attached Context ---\r\nEnglish attachment"),
            "한국어로 답해 줘",
        )
        nested = "~~~markdown\n```python\nx = 1\n```\n~~~\n여기서 check 합니다."
        self.assertEqual(E.clean(nested, rewrite=False, target="ko")[0], "~~~markdown\n```python\nx = 1\n```\n~~~\n여기서 확인 합니다.")
        four = "````md\n```python\nx = 1\n```\n````\n여기서 check 합니다."
        self.assertEqual(E.clean(four, rewrite=False, target="ko")[0], "````md\n```python\nx = 1\n```\n````\n여기서 확인 합니다.")

    def test_same_script_wrong_language_and_whole_rewrite(self):
        en_text = "Here is the complete explanation of how the parser works and what changed in the latest commit."
        self.assertEqual(E.wrong_language(en_text, "fr"), "en")
        zh_text = "这是关于系统架构和最新更改的完整中文说明，接下来请按以下步骤进行详细验证、全面检查和完整测试。"
        self.assertEqual(E.wrong_language(zh_text, "ja"), "zh")
        ru_text = "Это подробное объяснение того, как работает система и какие изменения были внесены."
        self.assertEqual(E.wrong_language(ru_text, "uk"), "ru")
        # Mixed/short Latin text inside French should NOT be treated as whole wrong language
        fr_mixed = "Le rendez-vous est important, however il faut attendre la réponse."
        self.assertIsNone(E.wrong_language(fr_mixed, "fr"))
        out, hits = E.clean(en_text, target="fr", rewriter=lambda ls, *a: ["Voici l'explication complète de fonctionnement." for _ in ls])
        self.assertIn("Voici", out)
        self.assertEqual(hits[0][:2], ("whole-rewrite", "en"))

    def test_allowed_ja_draft_preserves_punctuation(self):
        ja_draft = "아래와 같이 보내세요:\nお世話になっております。ご連絡ありがとうございます、「確認」しました。"
        out, hits = E.clean(ja_draft, rewrite=False, target="ko", allowed={"ko", "ja"})
        self.assertEqual((out, hits), (ja_draft, []))

    def test_structure_ok_and_relative_links(self):
        self.assertTrue(E._structure_ok("- [check details](https://example.com/foo)를 확인하세요.", "- [세부 사항 확인](https://example.com/foo)를 확인하세요."))
        self.assertTrue(E._structure_ok("자세한 내용은 https://example.com/docs에서 check하세요.", "자세한 내용은 https://example.com/docs 에서 확인하세요."))
        self.assertFalse(E._structure_ok("[설명](docs/check.md) 참고", "[설명](docs/확인.md) 참고"))
        self.assertTrue(E._structure_ok("[check details](docs/check.md) 참고", "[세부 설명](docs/check.md) 참고"))
        self.assertEqual(E.clean("[설명](docs/check.md) 참고", rewrite=False, target="ko")[0], "[설명](docs/check.md) 참고")

    def test_sentences_and_table_rows(self):
        s1 = "앞에 ``foo. bar`` 코드가 있고 뒤에 충분히 긴 한국어 문장이 이어져서 80자를 넘기고 details가 있습니다."
        self.assertEqual([s1[a:b] for a, b in E._sentences(s1)], [s1])
        s2 = "これは最初の文です。次の文にはcheckが入っています。さらに長い日本語の文が続きます。"
        self.assertEqual(len(E._sentences(s2)), 3)
        sent = []
        row = "| 항목 | " + "a " * 45 + "tricky한 설정과 one week 걸리는 긴 행입니다 |"
        E.clean(row, target="ko", rewriter=lambda ls, *a: (sent.extend(ls), [l.replace("tricky한", "까다로운") for l in ls])[1])
        self.assertEqual(sent[0], row)   # whole row; sent[1] is the second try of what stayed

    def test_gloss_records_hit_without_model_call_and_contractions(self):
        calls = []
        out, hits = E.clean("이것은 内定(내정)입니다.", target="ko", rewriter=lambda ls, *a: (calls.append(ls), ls)[1])
        self.assertEqual(out, "이것은 내정입니다.")
        self.assertEqual(calls, [])
        self.assertEqual([h[0] for h in hits], ["cjk-gloss"])
        self.assertEqual(E.detect_language("Aceasta și este o propoziție în limba română pentru tine."), "ro")
        fr_out, fr_hits = E.clean("Le rendez-vous est important, you can't ignore it.", rewrite=False, target="fr", mark=True)
        self.assertIn("can't⚠", fr_out)
        self.assertEqual([h[1] for h in fr_hits], ["can't"])
        noop_out, noop_hits = E.clean("오늘 tricky한 부분입니다.", target="ko", rewriter=lambda ls, *a: list(ls))
        self.assertEqual(noop_out, "오늘 tricky한 부분입니다.")
        self.assertEqual([h for h in noop_hits if h[0] == "rewritten"], [])

    def test_settings_validation_and_inline_precedence(self):
        d = tempfile.mkdtemp(prefix="pl-set-")
        p = os.path.join(d, "pure-language.json")
        with open(p, "w", encoding="utf-8") as fh:
            json.dump({"timeout": "bad", "max_lines": 7, "rewrite": "yes", "stop_action": "invalid"}, fh)
        cfg = S.load([p], inline={"max_lines": 12, "default_language": None, "mark": True})
        self.assertEqual(cfg["timeout"], 15)
        self.assertEqual(cfg["max_lines"], 12)
        self.assertIs(cfg["rewrite"], True)
        self.assertEqual(cfg["stop_action"], "rewrite")
        self.assertIs(cfg["mark"], True)
        cfg2 = S.load([], inline={"timeout": True, "max_lines": 9})
        self.assertEqual(cfg2["timeout"], 15)
        self.assertEqual(cfg2["max_lines"], 9)
        self.assertEqual(S.load([], inline={"default_language": " KO "})["default_language"], "ko")
        self.assertEqual(S.load([], inline={"default_language": "   "})["default_language"], "en")

    def test_plugin_yaml_plain_values_have_no_colon(self):
        # A ": " inside an unquoted value is a YAML mapping error: Hermes refused to install
        # 0.3.4 to 0.3.6 ("mapping values are not allowed here"). PyYAML is not a test
        # dependency, so plain scalars are checked by hand; quote any value with ": " or " #".
        with open(os.path.join(ROOT, "plugin.yaml"), encoding="utf-8") as fh:
            for no, line in enumerate(fh, 1):
                m = re.match(r"^\s*(?:- )?[A-Za-z_][\w-]*:\s+(.+?)\s*$", line)
                if not m or m.group(1)[0] in "\"'[{|>&*!":
                    continue
                self.assertNotIn(": ", m.group(1), "plugin.yaml line %d needs quotes" % no)
                self.assertNotIn(" #", m.group(1), "plugin.yaml line %d needs quotes" % no)

    def test_default_language_manifest_choices_and_descriptions(self):
        expected_codes = sorted(E._LANGS.keys())
        self.assertEqual(len(expected_codes), 54)
        with open(os.path.join(ROOT, "plugin.yaml"), encoding="utf-8") as fh:
            plugin_yaml = fh.read()
        m_block = re.search(r"(?ms)^  default_language:\r?\n((?:    .*\r?\n)+)", plugin_yaml)
        self.assertIsNotNone(m_block)
        block = m_block.group(1)
        m_choices = re.search(r"^\s*choices:\s*(\[[^\r\n]+\])\s*$", block, re.M)
        self.assertIsNotNone(m_choices)
        choices = json.loads(m_choices.group(1))
        self.assertEqual(choices, expected_codes)
        self.assertIn("no", choices)
        m_desc = re.search(r'^\s*description:\s*"([^"\r\n]+)"\s*$', block, re.M)
        self.assertIsNotNone(m_desc)
        yaml_desc = m_desc.group(1)
        for code, name in E.LANG_NAMES.items():
            self.assertIn(f"{code} ({name})", yaml_desc)

        with open(os.path.join(ROOT, "openclaw.plugin.json"), encoding="utf-8") as fh:
            oc_manifest = json.load(fh)
        dl = oc_manifest["configSchema"]["properties"]["default_language"]
        self.assertEqual(dl["default"], "en")
        self.assertEqual(dl["enum"], expected_codes)
        self.assertIn("no", dl["enum"])
        for code, name in E.LANG_NAMES.items():
            self.assertIn(f"{code} ({name})", dl["description"])
        self.assertEqual(oc_manifest["uiHints"]["default_language"]["label"], "Default language")

    def test_hermes_config_clean_msg_and_note_cache_scope(self):
        class Ctx:
            llm = None

            def __init__(self, values):
                self.values = values

            def get_config(self, key, default=None):
                return self.values.get(key, default)

        d = tempfile.mkdtemp(prefix="pl-hcfg-")
        with open(os.path.join(d, "pure-language.json"), "w", encoding="utf-8") as fh:
            json.dump({"default_language": "ja", "mark": True}, fh)
        saved = (H._hermes_home, H._CTX, dict(H._CFG._override))
        try:
            H._hermes_home = lambda: d
            H._CFG._override.clear()
            H._CTX = Ctx({"default_language": "fr"})
            self.assertEqual(H._CFG["default_language"], "fr")   # inline overrides pure-language.json
            self.assertIs(H._CFG["mark"], True)                  # unset key keeps json value
            # Host attached context must not pollute user_cjk / text, yet remains verbatim-exempt
            H._CTX = None
            H._CFG["default_language"] = "ko"
            msg = "설정 알려줘\n\n--- Attached Context ---\n📎 中小企業 note: Reading attached diagnostic line"
            H._on_pre_llm(session_id="att", user_message=msg, turn_id="ATT1")
            st = H._STATE[("turn", "ATT1")]
            self.assertEqual(st["text"], "설정 알려줘")
            self.assertNotIn("中小企業", st["user_cjk"])
            self.assertNotIn("diagnostic", st["user"])
            self.assertIn("Reading attached diagnostic line", st["attached"])
            out = H._on_transform(response_text="진단은 \"Reading attached diagnostic line\" 이고 中小企業입니다.",
                                  session_id="att", turn_id="ATT1")
            self.assertIn("Reading attached diagnostic line", out)
            self.assertIn("중소기업", out)
            # _NOTE_CACHE must be scoped by allowed languages
            saved_rw = H._rewriter
            calls = []
            try:
                note = "こんにちは、確認しています。"
                H._rewriter = lambda lines, *a: (calls.append(list(lines)), ["안녕하세요, 확인 중입니다."] * len(lines))[1]
                H._on_pre_llm(session_id="nc", user_message="일본어로 메일 초안 써줘", turn_id="NC1")
                self.assertIsNone(H._on_llm_request(request={"messages": [{"role": "assistant", "content": note, "tool_calls": [{"id": "1"}]}]},
                                                    session_id="nc", turn_id="NC1"))
                H._on_pre_llm(session_id="nc", user_message="한국어로만 정리해줘", turn_id="NC2")
                res = H._on_llm_request(request={"messages": [{"role": "assistant", "content": note, "tool_calls": [{"id": "1"}]}]},
                                        session_id="nc", turn_id="NC2")
                self.assertEqual(res["request"]["messages"][0]["content"], "안녕하세요, 확인 중입니다.")
                self.assertEqual(len(calls), 1)
            finally:
                H._rewriter = saved_rw
        finally:
            H._hermes_home, H._CTX = saved[0], saved[1]
            H._CFG._override.clear()
            H._CFG._override.update(saved[2])


class GluedUppercaseFragment(unittest.TestCase):
    """All-caps glued straight onto a Korean predicate ending (ECONOM합니다) is a
    mangled word, not an acronym: it must reach the rewriter, while acronyms
    with particles or compound nouns stay exempt."""

    def test_uppercase_predicate_fragments_are_rewritten(self):
        def fake(lines, *a):
            return ["이 조합이 가장 경제적입니다."] * len(lines)

        out, hits = E.clean("이 조합이 가장 ECONOM합니다.", target="ko", allowed={"ko"}, rewriter=fake)
        self.assertEqual(out, "이 조합이 가장 경제적입니다.")
        self.assertTrue(hits)

        samples = (
            "가드 한 줄(76토큰)만 남기는 조합이 가장 ECONOM합니다.",
            "이 조합이 가장 ECONOM한 편입니다.",
            "설정을 VERIFY했다.",
            "성능을 OPTIMIZE하는 중입니다.",
            "구조가 ECONOM적입니다.",
            "기능이 CLEAR됩니다.",
            "이 방식이 ECONOM스럽습니다.",
            "설정을 VERIFY할 수 있습니다.",
        )
        for text in samples:
            self.assertTrue(E.leaks(text, target="ko", allowed={"ko"}), text)
            self.assertIn("\u26a0", c(text), text)

        self.assertEqual(
            E.clean("설정을 CHECK합니다.", rewrite=False, target="ko", allowed={"ko"})[0],
            "설정을 확인합니다.",
        )
        self.assertEqual(
            E.clean("이건 CHECK는데 문제가 있습니다.", rewrite=False, target="ko", allowed={"ko"})[0],
            "이건 확인하는데 문제가 있습니다.",
        )

    def test_english_allowed_still_catches_glued_predicate(self):
        self.assertIn("\u26a0", c("이 조합이 가장 ECONOM합니다.", allowed={"ko", "en"}))
        for text in ("ECONOM is a quote", "REST를 설정합니다."):
            self.assertEqual(c(text, allowed={"ko", "en"}), text)

    def test_unregistered_acronyms_with_particles_and_nouns_stay_exempt(self):
        calls = []

        def counting_fake(lines, *a):
            calls.append(list(lines))
            return lines

        exempt_texts = (
            "CPU를 뽑고 API를 호출합니다.",
            "MVP를 정했습니다. PM과 회의합니다.",
            "PR합니다. QA합니다. UX적인 관점입니다.",
            "CORS를 설정하고 REST로 UUID가 전달됩니다.",
            "CRUD를 구현하고 CUDA에서 WASM을 실행합니다.",
            "GDPR을 준수하고 MBTI가 궁금하며 NASA에 보고합니다.",
            "OECD의 통계와 TOEIC을 준비하고 KOSPI가 올랐습니다.",
            "SQL의 CASE문과 UPDATE문을 비교하고 BASE를 기준으로 DONE으로 표시합니다.",
            "CORS적용과 GDPR적합, DHCP할당, OECD한국, AST해석, JSON함수, DOM하위.",
            "HTML합니다. JSON합니다. HTTP적인 구조입니다.",
            "가드 한 줄만 남기는 조합이 가장 ECONOM 입니다.",
        )
        for text in exempt_texts:
            self.assertEqual(c(text), text)
            self.assertEqual(E.leaks(text, target="ko", allowed={"ko"}), [], text)
            out, hits = E.clean(text, target="ko", allowed={"ko"}, rewriter=counting_fake)
            self.assertEqual(out, text)
            self.assertEqual(hits, [])
        self.assertEqual(calls, [])


class RewriterContextAndEmailFallback(unittest.TestCase):
    def test_rewriter_propagates_contextvars_to_worker_thread(self):
        scope_var = contextvars.ContextVar("test_secret_scope", default=None)
        seen = []

        class FakeLlm:
            def complete_structured(self, **kwargs):
                seen.append(scope_var.get())
                if scope_var.get() != "dodo-scope":
                    raise RuntimeError("missing contextvar scope in worker thread")
                return SimpleNamespace(parsed={"lines": ["지메일 받은편지함을 확인합니다."]})

        class FakeCtx:
            llm = FakeLlm()

        saved = (H._CTX, H._TASK_OK, dict(H._BREAKER))
        token = scope_var.set("dodo-scope")
        try:
            H._CTX = FakeCtx()
            H._TASK_OK = False
            H._BREAKER.update(until=0.0, fails=0)
            got = H._rewriter(["지메일收件함을 확인합니다."], "ko", frozenset({"ko"}), "확인해줘")
            self.assertEqual(got, ["지메일 받은편지함을 확인합니다."])
            self.assertEqual(seen, ["dodo-scope"])
            self.assertEqual(H._BREAKER["until"], 0.0)
        finally:
            scope_var.reset(token)
            H._CTX, H._TASK_OK = saved[:2]
            H._BREAKER.clear()
            H._BREAKER.update(saved[2])

    def test_chinese_email_fallback_words_and_model_first(self):
        out_inbox, hits_inbox = E.clean(
            "예약 작업이 지메일收件함을 읽기 전용으로 스캔합니다.",
            rewrite=False, target="ko", allowed={"ko"},
        )
        self.assertEqual(out_inbox, "예약 작업이 지메일수신함을 읽기 전용으로 스캔합니다.")
        self.assertNotIn("수건", out_inbox)
        self.assertTrue(hits_inbox)

        out_terms, _ = E.clean(
            "收件箱을 확인하고 发件箱과 邮箱와 邮件를 점검하세요.",
            rewrite=False, target="ko", allowed={"ko"},
        )
        self.assertEqual(out_terms, "받은편지함을 확인하고 보낸편지함과 메일함과 메일을 점검하세요.")

        seen = []

        def fake_rw(lines, *a):
            seen.extend(lines)
            return ["예약 작업이 지메일 받은편지함을 읽기 전용으로 스캔합니다."] * len(lines)

        out_rw, _ = E.clean(
            "예약 작업이 지메일收件함을 읽기 전용으로 스캔합니다.",
            target="ko", allowed={"ko"}, rewriter=fake_rw,
        )
        self.assertEqual(seen, ["예약 작업이 지메일收件함을 읽기 전용으로 스캔합니다."])
        self.assertEqual(out_rw, "예약 작업이 지메일 받은편지함을 읽기 전용으로 스캔합니다.")


# The Discord answer of 2026-12-03 18:29 (dodo): the user wrote "등록 2" in reply to a bot message,
# and the gateway put the channel history (English shutdown and cron notices) above it.
_DISCORD_MSG = (
    "[Context around the replied-to message]\n"
    "[hermes [bot]] ⚠️ Hermes is shutting down — your current task will be interrupted. When it is back "
    "online, send any message and I'll try to pick up where we left off.\n"
    "[hermes [bot]] ⚠️ Cron 'gmail-commit' failed: Script execution failed: [WinError 5] 액세스가 거부되었습니다. "
    "See the full run with `hermes cron runs 19684cb3ff15`; run it again with `hermes cron run 19684cb3ff15`, "
    "edit it with `hermes cron edit 19684cb3ff15`, or pause it with `hermes cron pause 19684cb3ff15`.\n"
    "[hermes [bot]] 🦤 **도도** — 약속 브리핑 · 2. **12/7(월) 17:00** — **株式会社MINOSYS(MINOSYS 주식회사) 1차 면접**\n"
    "\n[New message]\n등록 2")
_SUCH_LINE = ("참고: 방금 등록이 한 번 막혔어 — 캘린더库里 의존 패키지를 크론 실행 환경이 못 찾았거든. "
              "스크립트에 경로를 박아서 다시는 안 Suchように 고쳐놨으니 다음부터는 그냥 등록돼.")


class ChannelHistory(unittest.TestCase):
    """Channel history above the message is the host's, not the user's words."""

    def test_history_does_not_allow_english(self):
        self.assertEqual(E.strip_host_notes(_DISCORD_MSG), "등록 2")
        self.assertTrue(E.channel_context(_DISCORD_MSG).startswith("[Context around the replied-to message]"))
        self.assertEqual(E.channel_context("등록 2"), "")
        self.assertEqual(E.resolve_turn({}, "d", _DISCORD_MSG, default="ko"), ("ko", frozenset({"ko"}), False))
        # with English allowed, "Such" (not glued to Hangul) was not even found
        hits = E.leaks(_SUCH_LINE, target="ko", allowed=frozenset({"ko"}))
        self.assertIn("Such", [h[1] for h in hits])

    def test_hermes_keeps_history_quotable_only(self):
        H._on_pre_llm(session_id="ch", user_message=_DISCORD_MSG, turn_id="CH1")
        st = H._STATE[("turn", "CH1")]
        self.assertEqual(st["allowed"], frozenset({"ko"}))
        self.assertNotIn("shutting", st["user"])            # bot words are not the user's words
        self.assertIn("19684cb3ff15", st["attached"])        # but the answer may quote the history
        H._STATE.pop(("turn", "CH1"), None)

    def test_user_text_without_history_unchanged(self):
        msg = "참고용으로 붙여줄게.\nI now have thorough information. Let me compose the answer.\n\n이런 식이야"
        self.assertEqual(E.channel_context(msg), "")
        self.assertIn("en", E.resolve_turn({}, "u", msg, default="ko")[1])


class SecondTry(unittest.TestCase):
    """A line the model returns unchanged is sent once more with its leaked words marked."""

    def setUp(self):
        E._REWRITE_CACHE.clear()

    def tearDown(self):
        E._REWRITE_CACHE.clear()

    @staticmethod
    def echo_then_fix(calls):
        def rw(lines, target, allowed, sample):
            calls.append((list(lines), E.rewrite_instructions(target, allowed, sample, lines)))
            if not any(E.MARK_OPEN in l for l in lines):
                return list(lines)                       # first try: unchanged, as the local model did
            return [l.replace("안 ⟦Such⟧⟦ように⟧", "그런 일이 없도록").replace("⟦one week⟧", "일주일") for l in lines]
        return rw

    def test_unchanged_line_is_marked_and_fixed(self):
        calls = []
        line = "스크립트에 경로를 박아서 다시는 안 Suchように 고쳐놨으니 다음부터는 그냥 등록돼."
        out, hits = E.clean(line, target="ko", allowed=frozenset({"ko"}), rewriter=self.echo_then_fix(calls))
        self.assertEqual(out, "스크립트에 경로를 박아서 다시는 그런 일이 없도록 고쳐놨으니 다음부터는 그냥 등록돼.")
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[1][0], ["스크립트에 경로를 박아서 다시는 안 ⟦Such⟧⟦ように⟧ 고쳐놨으니 다음부터는 그냥 등록돼."])
        self.assertNotIn("⟦", calls[0][1])                   # the mark rule only when marks are sent
        self.assertIn("never just delete", calls[1][1])
        self.assertIn("rewritten", [h[0] for h in hits])
        # the same line later: fixed from the cache, no model call
        calls.clear()
        self.assertEqual(E.clean(line, target="ko", allowed=frozenset({"ko"}), rewriter=self.echo_then_fix(calls))[0], out)
        self.assertEqual(calls, [])

    def test_sentence_of_long_line(self):
        calls = []
        out, _ = E.clean(_SUCH_LINE, target="ko", allowed=frozenset({"ko"}), rewriter=self.echo_then_fix(calls))
        self.assertIn("다시는 그런 일이 없도록 고쳐놨으니", out)
        self.assertEqual(len(calls[0][0]), 2)                # both leaking sentences went first
        # only the one the rules cannot fix goes again (库里 has a reading the rules apply)
        self.assertEqual(calls[1][0], ["스크립트에 경로를 박아서 다시는 안 ⟦Such⟧⟦ように⟧ 고쳐놨으니 다음부터는 그냥 등록돼."])

    def test_no_second_try_when_failed_slow_or_tried(self):
        line = "반영까지 보통 one week 정도 걸립니다."
        calls = []
        E.clean(line, target="ko", rewriter=lambda ls, *a: (calls.append(ls), None)[1])
        self.assertEqual(len(calls), 1)                      # no answer: the route is down, do not ask again
        calls = []
        E.clean(line, target="ko", rewriter=self.echo_then_fix(calls), retry_within=-1)
        self.assertEqual(len(calls), 1)                      # slow first answer: no time for a second
        E._REWRITE_CACHE.clear()
        calls = []
        stubborn = lambda ls, *a: (calls.append(ls), list(ls))[1]
        self.assertEqual(E.clean(line, target="ko", rewriter=stubborn)[0], line)
        self.assertEqual(len(calls), 2)
        E.clean(line, target="ko", rewriter=stubborn)
        self.assertEqual(len(calls), 2)                      # both tries cached: no model call

    def test_marks_left_in_reply_are_rejected(self):
        calls = []
        line = "반영까지 보통 one week 정도 걸립니다."
        out, _ = E.clean(line, target="ko", rewriter=lambda ls, *a: (calls.append(ls), list(ls))[1])
        self.assertEqual(out, line)
        self.assertEqual(calls[1], ["반영까지 보통 ⟦one week⟧ 정도 걸립니다."])

    def test_mark_words(self):
        self.assertEqual(E._mark_words("a one week and week", ["week", "one week"]), "a ⟦one week⟧ and ⟦week⟧")


class HermesSecondTryAndLog(unittest.TestCase):
    def setUp(self):
        E._REWRITE_CACHE.clear()
        H._BREAKER.update(until=0.0, fails=0)
        self.saved = (H._CTX, H._call_model, H._CFG["log"])

    def tearDown(self):
        H._CTX, H._call_model = self.saved[:2]
        H._CFG["log"] = self.saved[2]
        H._BREAKER.update(until=0.0, fails=0)
        E._REWRITE_CACHE.clear()

    def test_discord_answer_fixed(self):
        class Ctx:
            llm = object()
        H._CTX = Ctx()
        calls = []
        H._call_model = SecondTry.echo_then_fix(calls)
        H._on_pre_llm(session_id="dc", user_message=_DISCORD_MSG, turn_id="DC1")
        out = H._on_transform(response_text=_SUCH_LINE, session_id="dc", turn_id="DC1")
        self.assertIn("다시는 그런 일이 없도록 고쳐놨으니", out)
        self.assertNotIn("Keep English", calls[0][1])         # English is not allowed in this turn

    def test_unfixed_leak_is_logged(self):
        class Ctx:
            llm = object()
        H._CTX = Ctx()
        H._call_model = lambda lines, *a: list(lines)        # the model never changes anything
        H._CFG["log"] = True
        path = H._log_path()
        if os.path.exists(path):
            os.remove(path)
        H._on_pre_llm(session_id="lg", user_message="언제 반영돼?", turn_id="LG1")
        self.assertIsNone(H._on_transform(response_text="반영까지 보통 one week 정도 걸립니다.",
                                          session_id="lg", turn_id="LG1"))
        with open(path, encoding="utf-8") as fh:
            self.assertIn("en-phrase-mark\tone week", fh.read())


class HookLauncher(unittest.TestCase):
    """hooks/run.sh finds a real Python; python3/python may be Windows Store stubs."""

    def test_hooks_use_launcher_with_fallback(self):
        with open(os.path.join(ROOT, "hooks", "hooks.json"), encoding="utf-8") as fh:
            hooks = json.load(fh)["hooks"]
        for event, arg in (("UserPromptSubmit", "prompt"), ("Stop", "stop"), ("PostToolUse", "tool"), ("SessionStart", "session")):
            cmd = hooks[event][0]["hooks"][0]["command"]
            self.assertTrue(cmd.startswith('sh "${CLAUDE_PLUGIN_ROOT}/hooks/run.sh" %s || python3 ' % arg), cmd)
        self.assertIn("display", hooks["MessageDisplay"][0]["hooks"][0]["command"])
        # Codex has no MessageDisplay: its manifest points at the same hooks without it
        with open(os.path.join(ROOT, ".codex-plugin", "plugin.json"), encoding="utf-8") as fh:
            codex_path = json.load(fh)["hooks"]
        with open(os.path.join(ROOT, codex_path), encoding="utf-8") as fh:
            codex = json.load(fh)["hooks"]
        self.assertEqual(sorted(codex), sorted(set(hooks) - {"MessageDisplay", "SessionStart"}))
        args = {"UserPromptSubmit": "prompt", "Stop": "stop", "PostToolUse": "tool"}
        for event in codex:
            h = codex[event][0]["hooks"][0]
            self.assertEqual(h["command"], hooks[event][0]["hooks"][0]["command"])
            # Codex runs hook commands through PowerShell on Windows: no sh, no ||, $env: only
            self.assertEqual(h["commandWindows"], '& "$env:PLUGIN_ROOT/hooks/run.cmd" %s' % args[event])
        with open(os.path.join(ROOT, "hooks", "run.sh"), "rb") as fh:
            self.assertNotIn(b"\r", fh.read())
        with open(os.path.join(ROOT, "hooks", "run.cmd"), "rb") as fh:
            body = fh.read()
        self.assertEqual(body.count(b"\n"), body.count(b"\r\n"))      # cmd labels need CRLF
        with open(os.path.join(ROOT, ".gitattributes"), encoding="utf-8") as fh:
            attrs = fh.read()
        self.assertIn("*.sh text eol=lf", attrs)
        self.assertIn("*.cmd text eol=crlf", attrs)

    def run_windows(self, event, payload, path, extra=None):
        """The hook's commandWindows run the way Codex runs it on Windows: through PowerShell."""
        import shutil
        if os.name != "nt":
            self.skipTest("Windows only")
        ps = shutil.which("powershell") or shutil.which("pwsh")
        if not ps:
            self.skipTest("no PowerShell")
        with open(os.path.join(ROOT, "hooks", "codex-hooks.json"), encoding="utf-8") as fh:
            hooks = json.load(fh)["hooks"]
        name = {"prompt": "UserPromptSubmit", "stop": "Stop", "tool": "PostToolUse"}[event]
        cmd = hooks[name][0]["hooks"][0]["commandWindows"]
        data = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, data, True)
        env = {k: v for k, v in os.environ.items() if k.upper() not in ("PATH", "CLAUDE_PLUGIN_DATA", "CLAUDE_PLUGIN_ROOT")}
        env.update({"PATH": path, "PLUGIN_ROOT": ROOT, "PLUGIN_DATA": data, "CODEX_HOME": data,
                    "PYTHONIOENCODING": "utf-8"}, **(extra or {}))
        p = subprocess.run([ps, "-NoLogo", "-NoProfile", "-Command", cmd], input=json.dumps(payload).encode(),
                           capture_output=True, env=env, timeout=120)
        self.assertEqual(p.returncode, 0, p.stderr.decode("utf-8", "replace"))
        return p.stdout.decode("utf-8").strip(), data

    def test_windows_launcher_finds_python(self):
        sysdir = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32")
        path = os.pathsep.join([os.path.dirname(sys.executable), sysdir, os.path.join(sysdir, "WindowsPowerShell", "v1.0")])
        out, data = self.run_windows("prompt", {"session_id": "w1", "turn_id": "t1", "hook_event_name": "UserPromptSubmit",
                                                "prompt": "테스트 결과 알려줘"}, path)
        self.assertIn("additionalContext", json.loads(out)["hookSpecificOutput"])
        with open(os.path.join(data, "python-path-win"), encoding="utf-8") as fh:
            self.assertTrue(fh.read().strip().split("|")[0].lower().endswith(".exe"))

    def test_windows_launcher_without_python_stays_quiet(self):
        sysdir = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32")
        empty = tempfile.mkdtemp()
        self.addCleanup(__import__("shutil").rmtree, empty, True)
        path = os.pathsep.join([sysdir, os.path.join(sysdir, "WindowsPowerShell", "v1.0")])
        extra = {"USERPROFILE": empty, "LOCALAPPDATA": empty, "ProgramFiles": empty}
        out, _ = self.run_windows("stop", {"session_id": "w2", "turn_id": "t1", "hook_event_name": "Stop",
                                           "last_assistant_message": "끝났습니다."}, path, extra)
        self.assertEqual(out, "{}")

    def run_sh(self, event, payload, env):
        import shutil
        sh = shutil.which("sh")
        if not sh:
            self.skipTest("no sh")
        p = subprocess.run([sh, os.path.join(ROOT, "hooks", "run.sh"), event], input=json.dumps(payload).encode(),
                           capture_output=True, env=env, timeout=60)
        self.assertEqual(p.returncode, 0)
        return p.stdout.decode("utf-8").strip(), p.stderr.decode("utf-8", "replace")

    def test_stub_pythons_are_skipped(self):
        # a folder whose python3 and python fail like the Store stubs, then the real one by path
        stubs = tempfile.mkdtemp(prefix="pl-stubs-")
        for name in ("python3", "python"):
            with open(os.path.join(stubs, name), "w", newline="\n") as fh:
                fh.write("#!/bin/sh\necho 'Python was not found; run without arguments to install' >&2\nexit 49\n")
            os.chmod(os.path.join(stubs, name), 0o755)
        real = tempfile.mkdtemp(prefix="pl-real-")
        with open(os.path.join(real, "py"), "w", newline="\n") as fh:
            fh.write('#!/bin/sh\n[ "$1" = -3 ] && shift\nexec "%s" "$@"\n' % sys.executable.replace("\\", "/"))
        os.chmod(os.path.join(real, "py"), 0o755)
        data = tempfile.mkdtemp(prefix="pl-data-")
        env = dict(os.environ, PATH=stubs + os.pathsep + real + os.pathsep + "/usr/bin" + os.pathsep + "/bin",
                   HOME=tempfile.mkdtemp(prefix="pl-home-"), CLAUDE_PLUGIN_DATA=data, CLAUDE_CONFIG_DIR=data)
        env.pop("PLUGIN_ROOT", None)
        out, err = self.run_sh("prompt", {"session_id": "sh1", "prompt": "면접은 몇 번 하나요?"}, env)
        self.assertNotIn("Python was not found", err)
        self.assertIn("한국어로 쓴다", json.loads(out)["hookSpecificOutput"]["additionalContext"])
        # the Python found is remembered, so later hooks (one per tool call) skip the search
        with open(os.path.join(data, "python-path"), encoding="utf-8") as fh:
            exe, arg = fh.read().split("\n")[:2]
        self.assertTrue(exe.endswith(os.path.basename(real) + "/py"), exe)
        self.assertEqual(arg, "-3")
        env["PATH"] = "/usr/bin" + os.pathsep + "/bin"   # the search alone would find nothing now
        out, _ = self.run_sh("prompt", {"session_id": "sh1", "prompt": "면접은 몇 번 하나요?"}, env)
        self.assertIn("한국어로 쓴다", json.loads(out)["hookSpecificOutput"]["additionalContext"])
        # a remembered Python that is gone falls back to the search
        os.remove(os.path.join(real, "py"))
        out, _ = self.run_sh("stop", {"session_id": "sh1"}, env)
        import shutil
        if shutil.which("python3", path=env["PATH"]) or shutil.which("python", path=env["PATH"]):
            # Linux has a Python in /usr/bin: the search finds it and remembers it instead
            with open(os.path.join(data, "python-path"), encoding="utf-8") as fh:
                self.assertNotIn(os.path.basename(real), fh.read())
        else:
            self.assertIn("no working Python", out)

    def test_no_python_says_so_once(self):
        data = tempfile.mkdtemp(prefix="pl-data-")
        env = dict(os.environ, PATH="/usr/bin" + os.pathsep + "/bin", HOME=tempfile.mkdtemp(prefix="pl-home-"),
                   CLAUDE_PLUGIN_DATA=data)
        env.pop("PLUGIN_ROOT", None)
        import shutil
        if shutil.which("python3", path=env["PATH"]) or shutil.which("python", path=env["PATH"]):
            self.skipTest("a Python is on the base PATH")
        out, _ = self.run_sh("stop", {}, env)
        self.assertIn("no working Python", json.loads(out)["systemMessage"])
        self.assertEqual(self.run_sh("stop", {}, env)[0], "{}")
        self.assertEqual(self.run_sh("prompt", {}, env)[0], "")


class LanguageSetting(unittest.TestCase):
    def test_regional_codes_names_and_aliases_become_table_codes(self):
        for value, code in [("ko-KR", "ko"), ("pt_BR", "pt"), ("zh-Hant-TW", "zh"), ("Korean", "ko"),
                            ("한국어", "ko"), ("日本語", "ja"), ("jp", "ja"), ("iw", "he"), ("nb", "no"),
                            (" KO ", "ko"), ("xx", "en"), ("xx-YY", "en"), ("", "en"), (None, "en"), (3, "en")]:
            self.assertEqual(E.normalize_language(value), code, value)
            self.assertEqual(S.load([], inline={"default_language": value})["default_language"],
                             "en" if value is None else code, value)

    def test_regional_default_does_not_flag_a_reply_in_that_language(self):
        target, allowed, _ = E.resolve_turn({}, "s", "ok", default=S.load([], inline={"default_language": "ko-KR"})["default_language"])
        self.assertEqual(target, "ko")
        self.assertIsNone(E.wrong_language("설정 파일을 확인했고 문제는 없습니다. 다음 단계로 진행하겠습니다.",
                                           target, allowed, min_letters=12))


class OwnWords(unittest.TestCase):
    def test_only_the_users_own_sentences(self):
        msg = ("gufo가 왜 느리지? `fastmode` 설정도 봐줘\n```\nconnection refused by remote server\n```\n"
               "[2026-12-06 10:00:01] ERROR timeout waiting for socket\n> quoted english text\n"
               "PS C:\\work> npm run build\nbuild failed with exit code 1\nhttps://example.com/docs/page 참고")
        self.assertEqual(E.own_words(msg), ["gufo", "fastmode"])

    def test_pasted_words_are_allowed_this_turn_only(self):
        d, h = tempfile.mkdtemp(prefix="pl-ow-"), tempfile.mkdtemp(prefix="pl-owh-")
        with open(os.path.join(h, "pure-language.json"), "w", encoding="utf-8") as fh:
            json.dump({"default_language": "ko"}, fh)
        env = dict(os.environ, CLAUDE_PLUGIN_DATA=d, CLAUDE_CONFIG_DIR=h)

        def run_hook(ev, payload):
            p = subprocess.run([sys.executable, os.path.join(ROOT, "hooks", "run.py"), ev],
                               input=json.dumps(payload).encode("utf-8"), capture_output=True, env=env, timeout=60)
            self.assertEqual(p.returncode, 0, p.stderr.decode("utf-8", "replace"))
            out = p.stdout.decode("utf-8").strip()
            return json.loads(out) if out else None

        run_hook("prompt", {"session_id": "ow", "prompt": "gufo에서 이 오류가 나와. 왜 그럴까?\n```\nconnection refused by remote server\n```"})
        stop = {"session_id": "ow", "stop_hook_active": False}
        # this turn may quote the pasted error
        self.assertIsNone(run_hook("stop", dict(stop, last_assistant_message="connection 오류는 서버가 꺼져 있어서 납니다.")))
        run_hook("prompt", {"session_id": "ow", "prompt": "고쳐줘."})
        # the next turn: the pasted words are no longer the user's, their own word still is
        self.assertIsNone(run_hook("stop", dict(stop, last_assistant_message="gufo 설정을 고쳤습니다.")))
        res = run_hook("stop", dict(stop, last_assistant_message="connection 설정을 고쳤습니다."))
        self.assertEqual(res["decision"], "block")
        self.assertIn("connection", res["reason"])


class StateFileOnWindows(unittest.TestCase):
    def setUp(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("pl_run_hook", os.path.join(ROOT, "hooks", "run.py"))
        self.run_mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.run_mod)
        self.dir = tempfile.mkdtemp(prefix="pl-wj-")

    def test_swap_retries_while_another_process_reads(self):
        path = os.path.join(self.dir, "s.json")
        real, calls = os.replace, []

        def flaky(src, dst):
            calls.append(1)
            if len(calls) < 3:
                raise PermissionError(13, "in use")
            real(src, dst)
        self.run_mod.os.replace = flaky
        try:
            self.run_mod._write_json(path, {"a": 1})
        finally:
            self.run_mod.os.replace = real
        self.assertEqual(len(calls), 3)
        with open(path, encoding="utf-8") as fh:
            self.assertEqual(json.load(fh), {"a": 1})

    def test_gives_up_without_leaving_the_temporary_file(self):
        path = os.path.join(self.dir, "t.json")

        def locked(src, dst):
            raise PermissionError(13, "in use")
        real = os.replace
        self.run_mod.os.replace = locked
        try:
            with self.assertRaises(PermissionError):
                self.run_mod._write_json(path, {"a": 1})
        finally:
            self.run_mod.os.replace = real
        self.assertEqual(os.listdir(self.dir), [])


class ArtifactCheck(unittest.TestCase):
    def test_doc_mixed_script_and_exemptions(self):
        # Mixed-script leak in Korean prose is caught; code block, inline code, URL, path, gloss, quote, table stay clean
        doc = (
            "---\ntitle: 处理\n---\n"
            "이 문서는 데이터를 处理합니다.\n\n"
            "내정 취소(内定取消し)와 처리(处理) 및 \"日本語の例\" 그리고 `处理`와 https://example.com/处理 참고.\n\n"
            "```py\n# 데이터를 处理한다\n```\n\n"
            "| 한국어 | 処理 | English |\n|---|---|---|\n| 정상 | 正常 데이터 | clean |\n\n"
            "내정(内定) → 채용(採用) <-> 保留\n"
        )
        hits = E.check_artifact(doc, path="README.md")
        self.assertEqual([(h[0], h[1]) for h in hits], [("artifact-doc", "处理"), ("artifact-doc", "正常")])
        self.assertEqual(E.check_artifact("처리(데이터를 处理한다)는 잘못입니다.", path="docs.md")[0][1], "处理")

    def test_code_comments_strings_and_exemptions(self):
        py = (
            "# -*- coding: utf-8 -*-\n"
            "#!/usr/bin/env python3\n"
            "# 설정을 处理합니다.\n"
            "\"\"\"단일 줄 处理 docstring\"\"\"\n"
            "re.compile(r\"处理\")\n"
            "msg = '로그를 Сохранить했습니다'\n"
            "ok = 'こんにちは'\n"
        )
        hits = E.check_artifact(py, path="mod.py")
        self.assertEqual([(h[0], h[1]) for h in hits], [
            ("artifact-comment", "处理"),
            ("artifact-string", "处理"),
            ("artifact-string", "Сохранить"),
        ])
        js = "// 데이터를 处理한다\nconst tmpl = `값 ${x}을 保存한다`;\nconst ok = \"こんにちは\";\n"
        self.assertEqual([(h[0], h[1]) for h in E.check_artifact(js, path="app.ts")], [
            ("artifact-comment", "处理"),
            ("artifact-string", "保存"),
        ])
        sql = "-- 쿼리 处理 주석\nSELECT '결과를 保存했습니다';"
        self.assertEqual([(h[0], h[1]) for h in E.check_artifact(sql, path="q.sql")], [
            ("artifact-comment", "处理"),
            ("artifact-string", "保存"),
        ])
        html = "<!-- 문서를 处理합니다 -->\n<div>정상</div>"
        self.assertEqual([(h[0], h[1]) for h in E.check_artifact(html, path="index.html")], [
            ("artifact-comment", "处理"),
        ])
        jsn = '{"ko": "저장", "ja": "保存", "err": "데이터를 处理하지 못했습니다"}'
        self.assertEqual([(h[0], h[1]) for h in E.check_artifact(jsn, path="locales.json")], [
            ("artifact-string", "处理"),
        ])
        # Greek math/SI variables and C/English prose
        self.assertEqual(E.check_artifact("// Δt = 5μs, α와 β는 정상이며 Ω는 저항입니다.", path="math.c"), [])
        self.assertEqual(
            [h[1] for h in E.check_artifact("// This parser handles configuration files safely without 修改 anything.", path="en.ts")],
            ["修改"],
        )
        # Japanese with simplified Chinese character vs valid JIS kanji
        self.assertEqual(
            [h[1] for h in E.check_artifact("// データを处理します\n// 日本の学校で議論します", path="ja.js")],
            ["处理"],
        )
        # Allowed requested language unglued vs glued
        self.assertEqual(E.check_artifact("// 한국어와 日本語 를 따로 씁니다.", path="mix.js", allowed={"ja"}), [])
        self.assertEqual([h[1] for h in E.check_artifact("// 日本語를 씁니다.", path="mix.js", allowed={"ja"})], ["日本語"])
        # Lockfiles, minified, and unknown extensions are skipped
        self.assertEqual(E.check_artifact("// 데이터를 处理한다", path="bundle.min.js"), [])
        self.assertEqual(E.check_artifact("// 데이터를 处理한다", path="package-lock.json"), [])
        self.assertEqual(E.check_artifact("// 데이터를 处理한다", path="image.png"), [])

    def test_old_text_diff_and_extract_edits(self):
        old = "// 기존 데이터 处理 라인"
        new = "// 기존 데이터 处理 라인\n// 새 데이터 保存 라인"
        self.assertEqual([(h[0], h[1]) for h in E.check_artifact(new, old_text=old, path="a.js")], [
            ("artifact-comment", "保存"),
        ])
        self.assertEqual(E.extract_artifact_edits("Write", {"file_path": "a.py", "content": "x = 1"}), [("a.py", "x = 1", "")])
        self.assertEqual(E.extract_artifact_edits("Edit", {"file_path": "a.ts", "old_string": "a", "new_string": "b"}), [("a.ts", "b", "a")])
        self.assertEqual(
            E.extract_artifact_edits("MultiEdit", {"file_path": "b.ts", "edits": [{"old_string": "x", "new_string": "y"}, {"file_path": "c.py", "new_string": "z"}]}),
            [("b.ts", "y", "x"), ("c.py", "z", "")],
        )
        self.assertEqual(E.extract_artifact_edits("NotebookEdit", {"notebook_path": "nb.ipynb", "new_source": "# 주석 处理"}), [("nb.ipynb", "# 주석 处理", "")])
        patch = "*** Begin Patch\n*** Update File: foo.py\n@@\n-old\n+new 处理\n*** Add File: bar.md\n+hello\n*** End Patch"
        self.assertEqual(E.extract_artifact_edits("apply_patch", patch), [("foo.py", "new 处理", "old"), ("bar.md", "hello", "")])
        self.assertEqual(E.extract_artifact_edits("Read", {"file_path": "a.py", "content": "x"}), [])

    def test_settings_validation(self):
        self.assertEqual(S.load([])["artifact_check"], "off")
        self.assertEqual(S.load([], inline={"artifact_check": "log"})["artifact_check"], "log")
        self.assertEqual(S.load([], inline={"artifact_check": "warn"})["artifact_check"], "warn")
        self.assertEqual(S.load([], inline={"artifact_check": "bogus"})["artifact_check"], "off")

    def test_claude_and_codex_hook_modes(self):
        import shutil
        d, h = tempfile.mkdtemp(prefix="pl-artd-"), tempfile.mkdtemp(prefix="pl-arth-")
        self.addCleanup(shutil.rmtree, d, True)
        self.addCleanup(shutil.rmtree, h, True)
        env = dict(os.environ, CLAUDE_PLUGIN_DATA=d, CLAUDE_CONFIG_DIR=h)

        def run_hook(ev, payload, extra_env=None):
            e = dict(env, **(extra_env or {}))
            p = subprocess.run([sys.executable, os.path.join(ROOT, "hooks", "run.py"), ev],
                               input=json.dumps(payload).encode("utf-8"), capture_output=True, env=e, timeout=60)
            self.assertEqual(p.returncode, 0, p.stderr.decode("utf-8", "replace"))
            out = p.stdout.decode("utf-8").strip()
            return json.loads(out) if out else None

        def set_cfg(cfg):
            with open(os.path.join(h, "pure-language.json"), "w", encoding="utf-8") as fh:
                json.dump(cfg, fh)

        # Default off: silent, no log
        set_cfg({"default_language": "ko"})
        run_hook("prompt", {"session_id": "a1", "prompt": "코드 고쳐줘"})
        self.assertIsNone(run_hook("tool", {
            "session_id": "a1", "tool_name": "Write",
            "tool_input": {"file_path": "app.py", "content": "# 데이터를 处理한다"},
        }))
        self.assertFalse(os.path.exists(os.path.join(h, "pure-language.log")))

        # log mode (even with log=False and tool_reminder=False): logs, emits nothing
        set_cfg({"default_language": "ko", "artifact_check": "log", "log": False, "tool_reminder": False})
        self.assertIsNone(run_hook("tool", {
            "session_id": "a1", "tool_name": "Write",
            "tool_input": {"file_path": "app.py", "content": "# 데이터를 处理한다"},
        }))
        with open(os.path.join(h, "pure-language.log"), encoding="utf-8") as fh:
            log_text = fh.read()
        self.assertIn("[app.py] artifact-comment\t处理", log_text)

        # warn mode: emits non-forcing advisory, respects old_string and requested_languages
        set_cfg({"default_language": "ko", "artifact_check": "warn"})
        run_hook("prompt", {"session_id": "a2", "prompt": "일본어로 예시 주석 써줘"})
        self.assertIsNone(run_hook("tool", {
            "session_id": "a2", "tool_name": "Edit",
            "tool_input": {"file_path": "a.js", "old_string": "// 기존 处理", "new_string": "// 기존 处理\n// 한국어와 日本語 를 따로 씁니다."},
        }))
        res = run_hook("tool", {
            "session_id": "a2", "tool_name": "Edit",
            "tool_input": {"file_path": "a.js", "old_string": "x", "new_string": "// 데이터를 处理한다"},
        })
        self.assertEqual(res["hookSpecificOutput"]["hookEventName"], "PostToolUse")
        self.assertIn("`a.js`", res["hookSpecificOutput"]["additionalContext"])
        self.assertIn("`处理`", res["hookSpecificOutput"]["additionalContext"])

        # Codex apply_patch end-to-end
        ch = tempfile.mkdtemp(prefix="pl-artc-")
        self.addCleanup(shutil.rmtree, ch, True)
        with open(os.path.join(ch, "pure-language.json"), "w", encoding="utf-8") as fh:
            json.dump({"default_language": "ko", "artifact_check": "warn"}, fh)
        cenv = dict(os.environ, PLUGIN_DATA=d, CODEX_HOME=ch, PLUGIN_ROOT=ROOT)
        run_hook("prompt", {"session_id": "cx", "turn_id": "t1", "prompt": "고쳐줘"}, cenv)
        cres = run_hook("tool", {
            "session_id": "cx", "turn_id": "t1", "tool_name": "apply_patch",
            "tool_input": "*** Begin Patch\n*** Update File: note.md\n@@\n-old\n+이 문장은 处理 문제입니다.\n*** End Patch",
        }, cenv)
        self.assertIn("`note.md`", cres["hookSpecificOutput"]["additionalContext"])
        self.assertIn("`处理`", cres["hookSpecificOutput"]["additionalContext"])

    def test_hermes_artifact_check_log_and_warn(self):
        import shutil
        d = tempfile.mkdtemp(prefix="pl-hart-")
        self.addCleanup(shutil.rmtree, d, True)
        saved = (H._hermes_home, dict(H._CFG._override))
        try:
            H._hermes_home = lambda: d
            H._CFG._override.clear()
            H._CFG["default_language"] = "ko"
            H._CFG["artifact_check"] = "log"
            H._CFG["log"] = False
            H._on_pre_llm(session_id="ha", user_message="고쳐줘", turn_id="HA1")
            H._on_post_tool(tool_name="write_file", result="ok", session_id="ha", turn_id="HA1",
                            tool_input={"path": "doc.md", "content": "여기는 处理 설명입니다."})
            self.assertTrue(os.path.exists(os.path.join(d, "logs", "pure-language.log")))
            log_out = H._on_tool_result(tool_name="write_file", result="ok", session_id="ha", turn_id="HA1")
            self.assertNotIn("doc.md", log_out or "")
            self.assertNotIn("处理", log_out or "")

            H._CFG["artifact_check"] = "warn"
            H._CFG["tool_reminder"] = False
            H._on_post_tool(tool_name="write_file", result="ok", session_id="ha", turn_id="HA1",
                            tool_input={"path": "doc.md", "content": "여기는 处理 설명입니다."})
            out = H._on_tool_result(tool_name="write_file", result="ok", session_id="ha", turn_id="HA1")
            self.assertIn("`doc.md`", out)
            self.assertIn("`处理`", out)
        finally:
            H._hermes_home = saved[0]
            H._CFG._override.clear()
            H._CFG._override.update(saved[1])
            H._STATE.pop(("turn", "HA1"), None)

    def test_self_audit_readmes_zero_false_positives(self):
        for name in ("README.md", "README.ko.md"):
            with open(os.path.join(ROOT, name), encoding="utf-8") as fh:
                self.assertEqual(E.check_artifact(fh.read(), path=name), [], name)


class AuditRegressions(unittest.TestCase):
    def test_code_block_does_not_flip_language_and_blank_lines_keep_short_latin(self):
        msg = ("이 코드 왜 안 돼?\n\n```python\n"
               "# This function computes the total score\n"
               "def compute_total(items):\n"
               "    return sum(items)\n```")
        target, _, _ = E.resolve_turn({}, "cb", msg, default="ko")
        self.assertEqual(target, "ko")

        memo = {"sticky": {}, "last": {"bl": "ko"}}
        q_blank = "> 先日はありがとうございました。\n\n> ご検討のほどよろしくお願いいたします。\n\ncontinue"
        self.assertEqual(E.resolve_turn(memo, "bl", q_blank, default="ko")[0], "ko")
        c_blank = "```\nfoo bar baz\n\nqux quux\n```\ncontinue"
        self.assertEqual(E.resolve_turn(memo, "bl", c_blank, default="ko")[0], "ko")

    def test_one_off_command_preserves_existing_sticky(self):
        memo = {}
        self.assertEqual(E.resolve_turn(memo, "st", "앞으로는 영어로 대답해줘", default="ko")[0], "en")
        self.assertEqual(E.resolve_turn(memo, "st", "이번에는 한국어로 답해줘", default="ko")[0], "ko")
        self.assertEqual(E.resolve_turn(memo, "st", "연봉 협상 팁 알려줘", default="ko")[0], "en")

    def test_marathi_mongolian_and_kazakh_detection(self):
        self.assertEqual(E.detect_language("हे खूप छान आहे आणि सोपे नाही"), "mr")
        self.assertEqual(E.detect_language("Энэ яаж ажилладаг вэ? Өдөр бүр."), "mn")
        self.assertEqual(E.detect_language("Энэ бол сайн байна"), "mn")
        self.assertEqual(E.detect_language("Бұл менің кітабым, қалайсыз? Және бұл өте жақсы."), "kk")
        self.assertEqual(E.detect_language("Привіт, як справи? Це дуже важливе питання."), "uk")

    def test_rewrite_cache_thread_safety(self):
        E._REWRITE_CACHE.clear()
        self.addCleanup(E._REWRITE_CACHE.clear)
        errs = []

        def worker(tid):
            try:
                for i in range(600):
                    k = ("ko", ("ko",), f"{tid}-{i % 200}")
                    E._cache_put(k, "값")
                    E._cache_has(k)
                    E._cache_get(k)
            except Exception as exc:
                errs.append(exc)

        threads = [threading.Thread(target=worker, args=(t,)) for t in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=10)
        self.assertEqual(errs, [])
        self.assertLessEqual(len(E._REWRITE_CACHE), E._CACHE_MAX)


if __name__ == "__main__":
    unittest.main(verbosity=1)
