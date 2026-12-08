#!/usr/bin/env python3
"""Check that the JavaScript engine (js/engine.mjs) gives the same results as the
Python engine (engine/core.py).

    python tests/parity.py                 # built-in cases
    python tests/parity.py extra.json      # plus extra cases (list of case objects)

Needs ``node`` on PATH (or NODE=/path/to/node).
"""
import json
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from engine import core as E  # noqa: E402

TEXTS = [
    "보통 one week 걸리고 中小企業 기준입니다.",
    "설정 파일은 `config.yaml`에 있고 tricky한 편입니다. 반영까지 보통 one week 정도 걸립니다.",
    "일본의 内定(내정) 취소 관련 법리입니다. 다릅니다.日本の中途採用에서는 서명을 요구합니다.",
    "1. **취소理由是 서면으로 요구합니다.** legally 다음을 순서대로 검토할 수 있습니다.",
    "「お忙しいところ」 문구와 正当한 이유, 女子 列車 比率 労働",
    "이건 check는데 Weight가 크고 log를 남깁니다. Actually 괜찮습니다.",
    "npm install 후 git push 하세요. cron 작업과 msiexec 인자 오류.",
    "Tracing is running, in memory mode with no dropped events.\n\n- **It starts on its own at boot.** "
    "`C:\\ProgramData\\trace.log` shows a successful start at 22:35.\n- **Use the computer as usual.** "
    "If a GPU timeout happens again, just tell me.\n\n```powershell\n& 'C:\\scratch\\x.ps1'\n```\n\n"
    "The most important item still open is changing your passwords.",
    "11: kd> cdb: Reading initial command 'lm m vgk*; q'\n결과에 \"Reading initial command 'lm m vgk*; q'\"만 있습니다.",
    "## 요약\n- `config.yaml`의 tricky한 설정은 보통 one week 걸립니다.\n| 표 | 값 |\n|---|---|\n| salary | 협의 |",
    "Open the file. 그리고 restart it.",
    "Le rendez-vous est important, however il faut attendre la réponse.",
    "Der Termin ist wichtig, because wir warten müssen.",
    "これは重要な会議です。그리고 资料は来週送ります。",
    "这个问题很重要，我们需要 확인 一下。",
    "Это важный вопрос, но the answer зависит от условий.",
    "수정본입니다.\n\nMEDIA:C:\\Users\\me\\Downloads\\【KOREC専用】履歴書_JANG_JOOWON_v2.xlsx\n"
    "- 파일은 C:\\Users\\x\\【KOREC専用】履歴書.pdf 그리고 ~/.hermes/専用/a.txt, /srv/専用/b.log 입니다.",
    "주소는 https://example.com/専用/a(b) 이고 (D:\\data\\履歴書.xlsx) 확인, 예/아니오와 and/or 표현.",
    "공유 폴더 \\\\srv\\share\\専用.pdf 와 ..\\docs\\専用.md 는 그대로, 専用 단어는 고칩니다.",
    "> 드라이버 파일 삭제 실패(재부팅 후 다시): Access to the path 'C:\\Windows\\System32\\AMDRyzenMasterDriver.sys' is denied.",
    "- `모두 지우기`는 커밋 `cf75bfb`(2026-11-28, \"feat(runtimes,downloads): pause engine downloads and add clear-all\")로 들어왔고, 현재 HEAD(`main`)에 포함돼 있습니다.",
    "- Access is denied. 입니다.",
    "pause engine downloads and add clear-all 입니다.",
    "- 상위 항목\n    - 하위 항목은 tricky한 편이고 one week 걸립니다.",
    "예시는 ``foo `bar` baz`` 와 tricky한 점입니다.",
    "```python\r\nx = 1\r\n```\r\n여기서 check 합니다.",
    "~~~markdown\n```python\nx = 1\n```\n~~~\n여기서 check 합니다.",
    "아래와 같이 보내세요:\nお世話になっております。ご連絡ありがとうございます、「確認」しました。",
    "- [check details](https://example.com/foo)와 [설명](docs/check.md)를 https://example.com/docs에서 check하세요.",
    "앞에 ``foo. bar`` 코드가 있고 뒤에 충분히 긴 한국어 문장이 이어져서 80자를 넘기고 details가 있습니다.",
    "これは最初の文です。次の文にはcheckが入っています。さらに長い日本語の文が続きます。最後にさらに長い説明があります。",
    "Le rendez-vous est important, you can't ignore it and don't wait.",
    "Here is the complete explanation of how the parser works and what changed in the latest commit.",
    "这是关于系统架构和最新更改的完整中文说明，接下来请按以下步骤进行详细验证、全面检查和完整测试。",
    "Это подробное объяснение того, как работает система и какие изменения были внесены.",
    "Aceasta și este o propoziție în limba română pentru tine.",
    "가드 한 줄(76토큰)만 남기는 조합이 가장 ECONOM합니다. VERIFY했다. OPTIMIZE하는 중이고 ECONOM적입니다.",
    "CORS를 설정하고 REST로 UUID가 전달되며 GDPR을 준수합니다. SQL의 CASE문과 UPDATE문, DHCP할당, OECD한국, CORS적용, PR합니다.",
    "예약 작업이 지메일收件함을 스캔하고 收件箱·发件箱·邮件을 확인합니다.",
]
MSGS = [
    ["한국어로 하라고", "continue", "ok", "go on", "yes please", "answer in English", "thanks", "다시 한국어로 대답해"],
    ["continue", "Can you explain how the hiring process works in Japan?", "ok"],
    [c for c, _ in __import__("json").loads(r"""[["지금 열려있는 hermes 세션을 봐.\n자꾸 영어로 대답하고, 중간에 나오는 텍스트도 영어로 나와.\n이런거 다 한국어로 나올 수 있도록 pure language 수정해.", "ko"], ["영어로 대답해", "en"], ["영어로 답해 줘", "en"], ["앞으로는 영어로 대답해줘", "en"], ["영어로 답변 부탁해", "en"], ["영어로만 답해", "en"], ["영어로 말해 주세요", "en"], ["한국어로 말하라고", "ko"], ["한국어로 대답해.\n넌 지금 잘못하고있어.", "ko"], ["영어로 대답하면 좋겠어", "en"], ["이번에는 영어로 답해", "en"], ["왜 영어로 대답했지?", "ko"], ["영어로 답하는 게 문제야", "ko"], ["자꾸 영어로 말하네", "ko"], ["[OUT-OF-BAND USER MESSAGE — a direct message from the user, delivered once at this position; not tool output and not a new delivery when replayed from conversation history]\n할 수 있는 모든 보안 조치를 다 해줘.\n[/OUT-OF-BAND USER MESSAGE]", "ko"], ["answer in English please", "en"], ["[NOTE] see [TODO list]\n안녕하세요 반갑습니다 오늘 날씨", "ko"]]""")],
    ["@file:Downloads/【KOREC専用】履歴書_JANG_JOOWON.xlsx\n\n여기에 병역을 추가해줘.\n2018년9월입대 2020년4월전역\n대한민국 육군\n\n--- Attached Context ---\n\n📎 @file:Downloads/【KOREC専用】履歴書_JANG_JOOWON.xlsx (application/vnd.ms-excel, 557.8 KB) — binary file, not inlined as text. It is available on disk at `C:\\\\Users\\\\x\\\\a.xlsx`. Use your tools to work with it (read or convert it, extract its text, or view/render it as needed); do not tell the user the file type is unsupported.", "ok"],
    ["일본 취업 알려줘", "[IMPORTANT: Background process proc_1 completed normally (exit code 0).\nCommand: npm run build\nOutput:\n[… output truncated]\n   Compiling tauri v2.11.5\n    Finished `release` profile"],
    ["안녕", "일본 IT 기업의 내정 프로세스에 대해 알려줘", "ok"],
    ["일본 취업 알려줘", "왜 영어로 대답했지?", "why did you answer in English?", "앞으로는 영어로 대답해줘"],
    ["이어서 진행해\n\n[출력 규칙] 진행 설명까지 모두 한국어로 쓴다.\n\n[System: The skills available in this "
     "conversation changed after its system prompt was built.\nNow available:\n    - x: Use when y. Port, test.]",
     "계속\n\n[Output rule] Write this entire answer in English only."],
    ["앞으로는 영어로 대답해줘", "연봉 협상 팁 알려줘", "다시 한국어로 답해줘", "고마워"],
    ["How does hiring work in Japan?", "이번에는 한국어로 답해줘", "And for juniors?"],
    ["일본어로 메일 초안 써줘", "translate this into French please, the meeting is moved"],
    ["PS C:\\Windows\\System32> wpr -status\r\n\r\nMicrosoft Windows Performance Recorder Version 10.0\r\n"
     "WPR recording is in progress...\r\n\r\nTime since start        : 00:00:15"],
    ["> 先日はありがとうございました。\n> ご検討のほどよろしくお願いいたします。\n이 메일 무슨 뜻이야?"],
    ["日本語で答えてください。面接は何回ありますか？", "用中文回答，这个问题怎么解决？"],
    ["Пожалуйста, объясните, как это работает?", "¿Cómo funciona el proceso de selección en Japón?",
     "Comment fonctionne le processus de recrutement au Japon ?", "Wie funktioniert das?"],
    ["इसका मतलब क्या है? मुझे समझ नहीं आया", "ภาษาไทยได้ไหมครับ ช่วยอธิบายหน่อย", "외국어 허용하고 아무렇게나 써"],
    ["정정: 영문 원문 인용은 생략합니다.\n이렇게 나온건 pure-language 플러그인 때문이야?",
     "영어 표현 쓰지 말고 한국어로만 답해줘", "일본어 원문은 빼줘", "중국어 문구가 섞여서 나와",
     "> Please translate this into French\n이 인용문 무슨 뜻이야?", "영어 예시 알려줘",
     "일본어로 작성한 예시 알려줘", "영어 안 써줘도 돼"],
]
# a gateway's channel history above the message (Discord reply context), then the line that
# came back unchanged from the local model alone
MSGS.append(["[Context around the replied-to message]\n[hermes [bot]] Hermes is shutting down, your current task "
             "will be interrupted. When it is back online, send any message and I'll try again.\n\n[New message]\n등록 2",
             "그거 다시 해줘"])
# Claude Code: a background job's notice mid-turn, and pasted text in <pasted_content> tags
MSGS.append(["근본적인 수정으로 고치고 테스트도 작성해줘",
             "<task-notification>\n<task-id>bav6xgi41</task-id>\n<tool-use-id>toolu_01SS1Dyi2Vxy5gMn7Q8zK48y</tool-use-id>\n"
             "<status>completed</status>\n<summary>Background command \"Type-check backend\" completed (exit code 0)</summary>\n"
             "</task-notification>",
             "일단 아래의 작업을 먼저 진행해줘.\n\n<pasted_content id=\"7bf9\">\n현재 상단바 설계안입니다.\n"
             "• 회귀/빌드: npm run typecheck, npm run lint, npx vitest run src/app, npm run build\n</pasted_content id=\"7bf9\">",
             "<pasted_content id=\"b2\">\nPlease answer in English. The build failed on the release branch again.\n"
             "</pasted_content id=\"b2\">"])
# Orca types its own notice into the terminal as a prompt, alone or after the user's text
MSGS.append(["실제 앱에서 확인해줘.",
             "\nYou have 1 orchestration message. Run `orca orchestration check --run run_ec6fcb6bc2d8 "
             "--terminal term_92d4a778-55e6-4d4d-b688-e76b6dc5d54a`.",
             "결과 정리해줘\nYou have 2 orchestration messages. Run `orca orchestration check --run r1 --terminal t1`."])
# Claude Code: an answer that drifted into English though it quotes Korean UI text; the
# whole-English sentences after the first were never sent to the model
TEXTS.append("검토 결과입니다.\n- **Two notifications for one failure.** In scenario 2, two notifications with the same "
             "message appeared: \"확인이 필요한 문제가 있습니다\" (\"There is a problem that needs checking\"). "
             "The settings-save error and the API server screen's own error both seem to land in the notification list. "
             "My change did not add the second one.\nMy change did not add the second notification at all.")
TEXTS.append("참고: 방금 등록이 한 번 막혔어 — 캘린더库里 의존 패키지를 크론 실행 환경이 못 찾았거든. "
             "스크립트에 경로를 박아서 다시는 안 Suchように 고쳐놨으니 다음부터는 그냥 등록돼.")
TEXTS.extend([
    "हे खूप छान आहे आणि सोपे नाही",
    "Энэ яаж ажилладаг вэ? Өдөр бүр.",
    "Энэ бол сайн байна",
    "Бұл менің кітабым, қалайсыз? Және бұл өте жақсы.",
    "Привіт, як справи? Це дуже важливе питання.",
])
MSGS.extend([
    ["이 코드 왜 안 돼?\n\n```python\n# This function computes the total score\ndef compute_total(items):\n    return sum(items)\n```",
     "이 설정 파일 봐줘\n\n```yaml\ndescription: keeps every answer in one language\n```"],
    ["> 先日はありがとうございました。\n\n> ご検討のほどよろしくお願いいたします。\n\ncontinue"],
    ["```\nfoo bar baz\n\nqux quux\n```\ncontinue"],
    ["앞으로는 영어로 대답해줘", "이번에는 한국어로 답해줘", "연봉 협상 팁 알려줘"],
])

TARGET_SETS = [("ko", ["ko"]), ("ko", ["ko", "ja"]), ("ko", ["ko", "en"]), ("en", ["en"]),
               ("ja", ["ja"]), ("zh", ["zh"]), ("fr", ["fr"]), ("de", ["de"]), ("ru", ["ru"]), ("uk", ["uk"])]


OWN_WORDS_MSG = ("gufo가 왜 느리지? `fastmode` 설정도 봐줘\n```\nconnection refused by remote server\n```\n"
                 "[2026-12-06 10:00:01] ERROR timeout waiting for socket\n> quoted english text\n"
                 "PS C:\\work> npm run build\nbuild failed with exit code 1\nhttps://example.com/docs/page 참고")


def builtin_cases():
    cases = [{"op": "detect", "text": t} for t in TEXTS + [m for ms in MSGS for m in ms]]
    cases += [{"op": "resolve", "msgs": ms, "def": d} for ms in MSGS for d in ("ko", "en")]
    for t in TEXTS:
        for target, allowed in TARGET_SETS:
            cases.append({"op": "clean", "text": t, "target": target, "allowed": allowed,
                          "user": "설정 알려줘",
                          "context": "Access is denied.\nReading initial command 'lm m vgk*; q'\n"
                                     "cf75bfb 2026-11-28 feat(runtimes,downloads): pause engine downloads and add clear-all"})
    for t in TEXTS:
        cases.append({"op": "rewrite", "text": t, "target": "ko", "allowed": ["ko"]})
        cases.append({"op": "rewrite", "text": t + " " + t, "target": "ko", "allowed": ["ko"]})
        cases.append({"op": "retry", "text": t, "target": "ko", "allowed": ["ko"]})
    cases.append({"op": "tech", "lines": TEXTS[7].split("\n") + MSGS[4][0].splitlines()})
    for v in ["ko", "KO", " ko-KR ", "pt_BR", "zh-Hant-TW", "Korean", "한국어", "日本語", "Español",
              "jp", "kr", "iw", "nb", "fil", "xx", "xx-YY", "", "en-", "-ko"]:
        cases.append({"op": "normlang", "value": v})
    for m in TEXTS + [m for ms in MSGS for m in ms] + [OWN_WORDS_MSG]:
        cases.append({"op": "ownwords", "text": m})
    artifact_cases = [
        {"new_text": "이 기능은 데이터를 处理합니다.\n\n```py\n# 处理\n```\n", "path": "README.md"},
        {"new_text": "| 한국어 | 処理 | English |\n|---|---|---|\n| 정상 | 正常 데이터 | clean |", "path": "README.md"},
        {"new_text": "내정 취소(内定取消し)와 처리(处理) 및 \"日本語の例\" 그리고 `处理`와 https://example.com/处理", "path": "docs.md"},
        {"new_text": "처리(데이터를 处理한다)는 잘못입니다.", "path": "docs.md"},
        {"new_text": "내정(内定) → 채용(採用) <-> 保留", "path": "docs.md"},
        {"new_text": "---\ntitle: 处理\n---\n깨끗한 한국어 문서입니다.", "path": "post.md"},
        {"new_text": "// 데이터를 处理한다\nconst msg = \"설정을 保存했습니다\";\nconst ok = \"こんにちは\";\nconst tmpl = `값 ${x}을 保存한다`;", "path": "app.ts"},
        {"new_text": "# 설정을 处理합니다.\n# -*- coding: utf-8 -*-\n\"\"\"단일 줄 处理 docstring\"\"\"\nre.compile(r\"处理\")\nmsg = '로그를 Сохранить했습니다'", "path": "mod.py"},
        {"new_text": "-- 쿼리 处理 주석\nSELECT '결과를 保存했습니다';", "path": "query.sql"},
        {"new_text": "<!-- 문서를 处理합니다 -->\n<div>정상</div>", "path": "index.html"},
        {"new_text": "{\"ko\": \"저장\", \"ja\": \"保存\", \"err\": \"데이터를 处理하지 못했습니다\"}", "path": "locales.json"},
        {"new_text": "// Δt = 5μs, α와 β는 정상이며 Ω는 저항입니다.", "path": "math.c"},
        {"new_text": "// 기존 데이터 处理 라인\n// 새 데이터 保存 라인", "old_text": "// 기존 데이터 处理 라인", "path": "a.js"},
        {"new_text": "// データを处理します\n// 日本の学校で議論します", "path": "ja.js"},
        {"new_text": "// This parser handles configuration files safely and reliably without 修改 anything.", "path": "en.ts"},
        {"new_text": "// 한국어와 日本語 를 따로 씁니다.", "path": "mix.js", "allowed": ["ja"]},
        {"new_text": "// 데이터를 处理한다", "path": "bundle.min.js"},
        {"new_text": "// 데이터를 处理한다", "path": "package-lock.json"},
        {"new_text": "// 데이터를 处理한다", "path": "image.png"},
        {"new_text": "Это важный вопрос, 확인 нужен.", "path": "ru.md"},
        {"new_text": "📎 `处理` 데이터를 保存한다", "path": "emoji.md"},
    ]
    for ac in artifact_cases:
        cases.append({"op": "artifact", **ac})
    cases += [
        {"op": "artifact_edits", "tool_name": "Write", "tool_input": {"file_path": "a.py", "content": "x = 1"}},
        {"op": "artifact_edits", "tool_name": "Edit", "tool_input": {"file_path": "a.ts", "old_string": "a", "new_string": "b"}},
        {"op": "artifact_edits", "tool_name": "MultiEdit", "tool_input": {"file_path": "b.ts", "edits": [{"old_string": "x", "new_string": "y"}, {"file_path": "c.py", "new_string": "z"}]}},
        {"op": "artifact_edits", "tool_name": "NotebookEdit", "tool_input": {"notebook_path": "nb.ipynb", "new_source": "# 주석 处理"}},
        {"op": "artifact_edits", "tool_name": "apply_patch", "tool_input": "*** Begin Patch\n*** Update File: foo.py\n@@\n-old\n+new 处理\n*** Add File: bar.md\n+hello\n*** End Patch"},
        {"op": "artifact_edits", "tool_name": "Edit", "tool_input": json.dumps({"file_path": "j.js", "old_string": "1", "new_string": "2"})},
        {"op": "artifact_edits", "tool_name": "Read", "tool_input": {"file_path": "a.py", "content": "x"}},
        {"op": "artifact_edits", "tool_name": "Bash", "tool_input": {"command": "echo hi"}},
    ]
    fb_hits = [["artifact-doc", "处理", "ctx"], ["artifact-doc", "保存", "ctx2"], ["artifact-doc", "处理", "dup"]]
    for tgt in ("ko", "en", "ja", "zh", "fr"):
        cases.append({"op": "artifact_feedback", "hits": fb_hits, "path": "src/a.py", "target": tgt})
        cases.append({"op": "artifact_feedback", "hits": fb_hits, "path": "", "target": tgt})
    for ctx in ("", "My change did not add the second notification at all."):
        cases.append({
            "op": "foreign_sentences",
            "text": "검토 결과입니다. 확인을 마쳤습니다.\nMy change did not add the second notification at all.",
            "target": "ko",
            "allowed": ["ko"],
            "context": ctx,
        })
        cases.append({
            "op": "foreign_sentences",
            "text": "설명은 `very/long/path/to/configuration/settings/file.yaml`에 있습니다. My change did not add the second notification at all.",
            "target": "ko",
            "allowed": ["ko"],
            "context": ctx,
        })
    return cases


def py_run(c):
    if c["op"] == "detect":
        return E.detect_language(c["text"])
    if c["op"] == "resolve":
        memo, out = {}, []
        for m in c["msgs"]:
            t, al, sk = E.resolve_turn(memo, "s", m, default=c["def"])
            req = E.requested_languages(m)
            out.append([t, sorted(al), sk, sorted(req), E.guard_for(t, frozenset({t} | req)),
                        E.guard_for(t, al, full=True)])
        return out
    if c["op"] == "clean":
        import re
        user = c.get("user", "")
        words = {w.lower() for w in re.findall(r"[A-Za-z]{2,}", user)}
        cjk = set(E._CJK_RE.findall(user)) | set(E._HANGUL_RUN.findall(user))
        text, hits = E.clean(c["text"], words, cjk, rewrite=False, target=c["target"],
                             allowed=frozenset(c["allowed"]), user_text=user, context=c.get("context", ""))
        marked, _ = E.clean(c["text"], words, cjk, rewrite=False, target=c["target"],
                            allowed=frozenset(c["allowed"]), user_text=user, context=c.get("context", ""),
                            mark=True)
        return [text, marked, [[h[0], h[1]] for h in hits],
                E.wrong_language(c["text"], c["target"], frozenset(c["allowed"]))]
    if c["op"] == "rewrite":
        import re
        fake = lambda lines, *a: [re.sub(r"[A-Za-z]{3,}", "말", l) for l in lines]
        text, hits = E.clean(c["text"], set(), set(), rewrite=True, target=c["target"],
                             allowed=frozenset(c["allowed"]), rewriter=fake, max_lines=20)
        return [text, [[h[0], h[1]] for h in hits]]
    if c["op"] == "retry":
        import re
        calls = []

        def fake(lines, target, allowed, sample):   # unchanged first; marked words replaced on the second try
            calls.append([list(lines), E.rewrite_instructions(target, allowed, sample, lines)])
            return [re.sub("⟦[^⟧]*⟧", "그것", l) for l in lines]
        E._REWRITE_CACHE.clear()
        text, hits = E.clean(c["text"], set(), set(), rewrite=True, target=c["target"],
                             allowed=frozenset(c["allowed"]), rewriter=fake, max_lines=20)
        E._REWRITE_CACHE.clear()
        return [text, [[h[0], h[1]] for h in hits], calls]
    if c["op"] == "tech":
        return sorted(E.technical_lines(c["lines"]))
    if c["op"] == "normlang":
        return E.normalize_language(c["value"])
    if c["op"] == "ownwords":
        return E.own_words(c["text"])
    if c["op"] == "artifact":
        return [list(h) for h in E.check_artifact(c["new_text"], old_text=c.get("old_text", ""),
                                                 path=c.get("path", ""), allowed=frozenset(c.get("allowed") or ()))]
    if c["op"] == "artifact_edits":
        return [list(e) for e in E.extract_artifact_edits(c.get("tool_name", ""), c.get("tool_input"))]
    if c["op"] == "artifact_feedback":
        return E.artifact_feedback(c.get("hits") or [], path=c.get("path", ""), target=c.get("target", "ko"))
    if c["op"] == "foreign_sentences":
        return [list(h) for h in E.foreign_sentence_hits(c["text"], target=c["target"],
                                                          allowed=frozenset(c["allowed"]),
                                                          context=c.get("context", ""))]
    return None


def main():
    cases = builtin_cases()
    if len(sys.argv) > 1:
        with open(sys.argv[1], encoding="utf-8") as fh:
            cases += json.load(fh)
    node = os.environ.get("NODE", "node")
    p = subprocess.run([node, os.path.join(ROOT, "js", "parity_runner.mjs")],
                       input=json.dumps(cases).encode("utf-8"), capture_output=True, timeout=600)
    if p.returncode:
        sys.exit(p.stderr.decode("utf-8", "replace"))
    js = json.loads(p.stdout.decode("utf-8"))
    bad = 0
    for c, j in zip(cases, js):
        want = json.loads(json.dumps(py_run(c), ensure_ascii=False))
        if want != j:
            bad += 1
            if bad <= 15:
                print("MISMATCH", json.dumps(c, ensure_ascii=False)[:300])
                print("  py:", json.dumps(want, ensure_ascii=False)[:600])
                print("  js:", json.dumps(j, ensure_ascii=False)[:600])
    print("%d cases, %d mismatches" % (len(cases), bad))
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
