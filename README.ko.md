# pure-language (한국어 안내)

답변을 **한 가지 언어로만** 유지하는 플러그인입니다. 답변 언어를 정해서 모델에게 미리 알려 주고, 완성된 답변에 다른 언어의 단어나 글자가 섞였는지 검사합니다. 예를 들어 한국어 답변에 끼어든 영어 단어, 일본어 답변에 섞인 중국어 글자, 영어 답변 속 한글을 잡아냅니다.

**헤르메스 에이전트**, **클로드 코드**, **코덱스**, **오픈클로**, **파이**, **오 마이 파이**, **오픈코드**, **딥시크 하네스(`dsh`)**에서 쓸 수 있습니다. 파이썬 엔진은 표준 라이브러리만, 자바스크립트 엔진(오픈클로, 파이, 오 마이 파이, 오픈코드, 딥시크 하네스용)은 외부 꾸러미 없이 동작합니다. 두 엔진은 같은 단어표를 읽고, 같은 결과를 내는지 시험으로 확인합니다(`tests/parity.py`).

## 답변 언어를 정하는 순서

1. 메시지에 명시적 명령이 있으면 그 언어로 정하고, 대화가 끝날 때까지 유지합니다. 예: `영어로 답해줘`, `answer in English`. `이번에는`처럼 한 번만이라는 표현이 있으면 그 턴에만 적용합니다.
2. 명령이 없으면 사용자가 쓴 문장의 언어를 따릅니다. 붙여넣은 인용문과 코드는 빼고 판단합니다. 클로드 코드가 붙여넣은 글을 감싸는 `<pasted_content>` 부분도 인용문처럼 다룹니다.
3. 너무 짧은 메시지는 직전 언어를 유지하고, 그것도 없으면 `default_language` 설정을 따릅니다(기본값 `en`).

코드 블록과 인라인 코드, 인터넷 주소, 파일 경로(윈도우, 공유 폴더, `~/`, `/usr/...` 형태)와 헤르메스 `MEDIA:` 줄은 고치지 않습니다. 경로 속 한자 한 글자만 바뀌어도 다른 파일을 가리키게 되기 때문입니다.

붙여넣은 명령 창 내용, 기록, 오류 추적(`PS C:\>`, `$`, `kd>` 같은 입력 표시, 색상 부호, 시각 표시 등)은 언어 판단에서 빼고, 답변 속 그런 줄도 고치지 않습니다. 이번 턴에 실행한 명령이나 도구의 출력을 그대로 옮겨 적는 것도 허용합니다. 다만 세 단어 이상(한중일 글자는 열 자 이상)이거나 기술 문자열일 때만 인용으로 보므로, 출력에서 단어 하나만 가져와 섞으면 여전히 섞임으로 잡습니다.

명령 입력 줄(`PS C:\> wpr -status`) 뒤에 이어지는 줄은 다른 문자로 된 줄이나 질문이 나올 때까지 명령 출력으로 봅니다. 그래서 출력만 붙여넣은 메시지를 받아도 답변 언어가 영어로 바뀌지 않습니다.

답변 전체가 다른 언어로 쓰였으면(한국어 대화에 영어 답변 등) 헤르메스, 파이, 오 마이 파이, 딥시크 하네스는 문장 줄을 한 번에 모두 다시 씁니다. 코드와 목록 구조는 유지하고, 실패하면 답변을 건드리지 않습니다. 오픈코드, 클로드 코드, 코덱스는 같은 답을 올바른 언어로 다시 쓰게 합니다.

`일본어로 메일 초안 써줘`처럼 일부만 외국어인 요청은 답변 언어를 그대로 두고 그 언어를 허용합니다. 54개 언어, 22가지 문자를 알아봅니다.

언어 지정은 요청일 때만 명령으로 봅니다. `영어로 대답해`, `영어로 답해 줘`는 명령이지만, `왜 영어로 대답했지?`, `자꾸 영어로 대답하고`처럼 지난 답변을 묻거나 설명하는 말은 언어를 바꾸지 않습니다. 도구가 메시지에 덧붙이는 안내문(`[System: ...]`, `[OUT-OF-BAND USER MESSAGE …]`, `@file:` 첨부 아래의 `--- Attached Context ---` 부분)과 이 플러그인이 넣은 규칙 줄도 언어 판단에서 빼고, 백그라운드 작업 완료 알림(클로드 코드의 `<task-notification>` 포함)처럼 도구가 보낸 메시지와 `continue`, `ok`처럼 영어 몇 단어뿐인 메시지는 직전 언어를 유지합니다.

## 지시문 문구

지시문은 외국어 용어를 한국어로 옮겨 쓰고, 원문이 꼭 필요할 때만 처음 한 번 괄호 안 백틱으로 덧붙이라고 요구합니다. 예: 내정 취소(`内定取消し`). 예전 문구("외국어 원문은 백틱 안에 쓴다")는 모델이 원문을 번역하지 않고 백틱에 넣어 그대로 쓰게 만들었습니다. 붙여넣은 자료의 언어는 인용으로만 허용하고 지시문에 "허용"이라고 알리지 않습니다. 알리면 모델이 그 언어로 써도 된다고 받아들이기 때문입니다.

## 도구별 동작

| 도구 | 답변 전 지시문 | 섞인 답변 처리 |
|---|---|---|
| 헤르메스 | `pre_llm_call` | 다시 쓴 답변으로 **바꿔치기** |
| 오 마이 파이 | 숨은 메시지(`before_agent_start`) | 완성된 답변을 **바꿔치기**(`assistant_message`), 글이 흘러나오는 동안에는 섞인 단어를 화면에서 가림. 답변 전체가 다른 언어로 남았을 때만 다시 쓰게 함(`session_stop`) |
| 파이 | 숨은 메시지(`before_agent_start`) | 완성된 답변을 **바꿔치기**(`message_end`), 끝나면 화면도 교정본으로 다시 그림. 답변 전체가 다른 언어로 남았을 때만 다시 쓰게 함(`agent_before_settle`) |
| 오픈클로 | `before_prompt_build` | 초안을 돌려보내 모델이 답변을 다시 쓰게 함(`before_agent_finalize`), 나가는 답변도 교정 |
| 딥시크 하네스 | `systemPrompt.section` | 본문 블록(`text`)이 완성될 때마다 스트림 안에서 미리 고쳐 **바꿔치기**(`llm/stream`), 답변 전체가 다른 언어로 남았을 때만 다시 쓰게 함(`agent/turn-stopping`) |
| 오픈코드 (v2) | `session.hook("context")` | 응답 완료 직전(`experimental.idle`)에 검사해, 문장을 되풀이하지 않고 `원어` → 번역 목록만 덧붙이게 함(`session.synthetic`) |
| 클로드 코드 | `UserPromptSubmit` | 섞인 줄을 **화면에 표시하기 전에 고쳐서** 보여 줌(`MessageDisplay`). 답변과 진행 설명 모두 해당하며, 대화 기록에는 원문이 남음. 진행 설명이 다른 언어로 나가면 도구 결과 옆에 교정 문구도 붙임(`PostToolUse`). 세션을 시작하거나 이어 갈 때 답변이 다른 언어로 바뀌기 쉬운 순간(다른 언어 도구 출력을 읽은 직후, 다른 언어로 코드·커밋 메시지를 쓴 직후 등)을 미리 짚어 줌(`SessionStart`) |
| 코덱스 | `UserPromptSubmit` | 문장을 되풀이하지 않고 `원어` → 번역 목록만 덧붙이게 함(`Stop`). 진행 설명이 다른 언어로 나가면 도구 결과 옆에 교정 문구를 붙임(`PostToolUse`) |

섞인 줄은 기본적으로 **모델이 다시 씁니다**. 단어표와 한자 독음으로 고치면 문장이 어색해질 수 있어서, 모델 호출이 실패했을 때만 씁니다. 비용을 줄이려면 `"local_fix": "first"`로 규칙 교정을 먼저 쓰게 할 수 있습니다.

### 도구별 한계

- **파이**: 답변 글자를 그리는 연결 지점이 없어서, 글이 흘러나오는 동안에는 섞인 단어가 잠깐 보입니다. 답변이 끝나면 교정본으로 바뀝니다.
- **오 마이 파이**: 흘러나오는 글을 가리려면 `omp config set extensionRenderers.assistantText true`를 켜야 합니다.
- **헤르메스 진행 설명**(도구 호출 사이의 짧은 글): 쓰이는 대로 화면에 나가므로, 다른 언어로 나간 진행 설명은 사후에만 바로잡힙니다(다음 도구 결과로 모델에게 알리고, 이후 요청에서는 고친 문장을 보여 줌). `transform_interim_message` 연결 지점이 있는 헤르메스에서 `"hold_stream": true`로 두면, 진행 설명을 화면에 내보내기 전에 고치고 끝내 고치지 못한 것은 내보내지 않습니다. 대신 답변이 흘러나오지 않고 다 쓴 뒤 한 번에 나옵니다.
- **오픈클로를 클로드 코드 로그인으로 쓸 때**(`claude-cli` 실행 방식): 답변 확정 직전과 기록 저장 단계에 연결 지점이 없어서, 지시문과 나가는 답변만 처리합니다. 저장된 기록에는 원래 답변이 남습니다. 키로 연결한 모델은 전 과정을 처리합니다.
- **오픈코드 (v2)**: v2에서 기존 `experimental.text.complete` 연결 지점이 사라져 스트리밍된 답변을 제자리에서 고칠 수 없습니다. 메시지를 고치는 수단이 없고, 모델 호출 연결 지점(`aisdk`)도 AI SDK 제공자에만 적용됩니다. 대신 응답 완료 직전(`experimental.idle`)에 섞임을 확인해 같은 턴 안에서 바꿀 표현 목록만 덧붙이게 합니다.
- **딥시크 하네스 (`dsh`)**: 기본값(`"stream_buffer": true`)에서는 생각(`reasoning`)과 도구 호출은 실시간으로 보여 주고, 본문(`text`) 블록만 완성 시점에 정제해 화면과 기록에 깨끗한 글만 남깁니다. 실시간 글자 출력이 필요하면 `"stream_buffer": false`로 꺼 두면 스트리밍 중 버퍼링 없이 사후 정정 목록(`agent/turn-stopping`)으로 동작합니다.
- **윈도우의 오픈클로**: 실행 중인 게이트웨이에서 플러그인을 다시 읽으면 권한 오류(`EPERM`)가 날 수 있습니다. 게이트웨이를 다시 시작하면 됩니다.

## 설치

```bash
# 헤르메스
hermes plugins install joowon-jang/pure-language
hermes plugins enable pure-language

# 클로드 코드
claude plugin marketplace add joowon-jang/pure-language
claude plugin install pure-language@pure-language

# 코덱스 (설치 후 /hooks 에서 세 연결 지점을 신뢰 허용해야 동작)
codex plugin marketplace add joowon-jang/pure-language
codex plugin add pure-language@pure-language
# 클로드 코드와 코덱스는 파이썬 3.8 이상이 필요합니다. python3, python, py -3 순서로 찾고,
# 윈도의 마이크로소프트 스토어 안내용 python3/python은 건너뜁니다.
# 찾은 파이썬 경로는 플러그인 데이터 폴더의 python-path에 기억합니다. 파이썬을 옮겼다면 이 파일을 지우세요.
# 윈도의 코덱스는 연결 지점 명령을 파워셸로 실행하고 보통 sh가 없으므로 hooks/run.cmd를 씁니다
# (같은 순서로 찾고 python-path-win에 기억). 0.3.5 이하에서 업데이트했다면 /hooks 에서 다시 허용하세요.
# 클로드 코드에서는 섞인 줄을 사용자의 claude 명령(claude -p, 기본 haiku 모델, 도구·설정·세션 저장 없음)으로
# 다시 써서 표시합니다. 깨끗한 줄은 바로 나오고, 섞인 줄은 몇 초 기다린 뒤 고쳐진 채로 나옵니다.
# 화면에서 이미 고쳤으므로 정정 턴을 따로 만들지 않습니다.

# 오 마이 파이
omp plugin install github:joowon-jang/pure-language
omp config set extensionRenderers.assistantText true

# 파이
pi install git:github.com/joowon-jang/pure-language

# 오픈클로
openclaw plugins install git:github.com/joowon-jang/pure-language --force --accept-capabilities
openclaw config set plugins.entries.pure-language.hooks.allowConversationAccess true

# 오픈코드 (v2)
opencode plugin add github:joowon-jang/pure-language

# 딥시크 하네스 (dsh) — CLI 프로필: tui, dsh-tui, web 등 (desktop은 Desktop 앱이나 번들 dsh 사용)
dsh plugin --profile <프로필> add github:joowon-jang/pure-language
```

클로드 코드에서는 클로드 코드 자체의 응답 언어 설정도 함께 켜는 것을 권합니다. `~/.claude/settings.json`에 아래처럼 적으면 클로드 코드가 "항상 이 언어로 답하라"는 지시를 모델에 직접 전달합니다. 플러그인의 규칙은 매 턴 덧붙는 문구라서, 이 설정과 함께 쓰면 진행 설명이 다른 언어로 바뀌는 일이 줄어듭니다. 값은 언어 코드가 아니라 언어 이름입니다.

```json
{ "language": "korean" }
```

## 업데이트

| 도구 | 명령 | 참고 |
|---|---|---|
| **헤르메스** | `hermes plugins install joowon-jang/pure-language --ref <40자리 커밋 SHA> --force` | `hermes plugins update pure-language`는 카탈로그 고정 커밋만 따라가서 몇 버전씩 늦을 수 있습니다. 저장소의 커밋을 지정해 설치하면 바로 갱신되고 활성 상태도 유지됩니다. `hermes plugins list`의 출처가 `git pinned@<커밋>`이면 됩니다 |
| **클로드 코드** | `claude plugin marketplace update pure-language` 후 `claude plugin update pure-language@pure-language` | 적용하려면 세션 재시작 |
| **코덱스** | `codex plugin marketplace upgrade pure-language` 후 `codex plugin add pure-language@pure-language` | 마켓플레이스 갱신만으로는 설치본이 바뀌지 않고 `plugin add`가 새 버전을 설치합니다. 코덱스를 다시 시작하고, 연결 지점이 바뀌었으면 `/hooks`에서 다시 허용 |
| **오 마이 파이** | `omp plugin install github:joowon-jang/pure-language --force` | 실행 중인 `omp` 세션은 재시작 필요 |
| **파이** | `pi update git:github.com/joowon-jang/pure-language` | `pi update`로 전체 확장 갱신 가능 |
| **오픈클로** | `openclaw plugins update pure-language` | 또는 `openclaw plugins install git:github.com/joowon-jang/pure-language --force --accept-capabilities` 재설치, 윈도우에서는 게이트웨이 재시작. 깃 저장소에서 설치하면 `plugins list`에 출처 검증 실패(`provenance-invalid`)가 보이지만 상태는 `loaded`로 정상 동작 |
| **오픈코드 (v2)** | `opencode plugin remove github:joowon-jang/pure-language` 후 `~/.cache/opencode/npm/git-pure-language-*` 폴더를 지우고 `opencode plugin add github:joowon-jang/pure-language` | `opencode plugin update`는 npm 패키지만 갱신합니다. 캐시의 잠금 파일이 처음 설치한 커밋을 고정하므로 `update`도, 다시 `add`해도 바뀌지 않습니다. 설치된 커밋은 `opencode plugin list`로 확인 |
| **딥시크 하네스 (`dsh`)** | `dsh plugin --profile <프로필> add github:joowon-jang/pure-language` | 또는 `dsh plugin --profile <프로필> update pure-language` (`desktop`은 앱 내 또는 번들 `dsh` 사용) |

## 비용 줄이기

- 매 턴 붙이는 지시문은 한 줄(40~100자)입니다. 긴 지시문(약 300자)은 섞임이 발견된 다음 턴에만 씁니다.
- 깨끗한 답변은 모델을 호출하지 않습니다.
- 다시 쓰게 할 때는 섞인 줄(긴 줄은 섞인 문장)만 보냅니다. 결과는 저장해 두고 다시 씁니다.
- 다시 쓰기 모델은 작은 모델이면 충분합니다. 시험에서는 `claude-haiku-4-5`로 충분했습니다.
- 비용을 더 줄이려면 `"local_fix": "first"`로 두고 `stop_min_hits`를 높입니다.

## 설정

설정 파일은 선택 사항입니다.

| 도구 | 파일 |
|---|---|
| 헤르메스 | `$HERMES_HOME/pure-language.json` |
| 클로드 코드 | `~/.claude/pure-language.json` |
| 코덱스 | `$CODEX_HOME/pure-language.json` |
| 오 마이 파이 | `~/.omp/agent/pure-language.json` |
| 파이 | `~/.pi/agent/pure-language.json` |
| 오픈클로 | `openclaw.json`의 `plugins.entries.pure-language.config`, 또는 `~/.openclaw/pure-language.json` |
| 오픈코드 | `~/.config/opencode/pure-language.json`(또는 `$OPENCODE_CONFIG_DIR`), 플러그인 옵션, 또는 `~/.pure-language/settings.json` |
| 딥시크 하네스 | `$DSH_HOME/pure-language.json`(기본 `~/.dsh`), `cordis.patch.yml`의 `config`, 또는 `~/.pure-language/settings.json` |

헤르메스, 오픈코드, 딥시크 하네스에서는 도구 결과가 돌아올 때마다 답변 언어 규칙 한 줄을 덧붙입니다. 영어 출력을 읽은 직후 쓰는 진행 설명이 영어로 바뀌는 것을 막기 위해서입니다. (헤르메스에서는 진행 설명이 다른 언어로 나가면 다음 도구 결과에 교정 문구를 붙이고, 이후 요청에서는 고친 문장을 보여 줍니다.) 클로드 코드와 코덱스에서는 도구 호출 직전의 진행 설명이 다른 언어였을 때만 그 도구 결과 옆에 교정 문구를 붙입니다. 끄려면 `"tool_reminder": false`로 둡니다.

모델도 규칙도 고치지 못한 단어는 기본적으로 쓰인 그대로 둡니다. ⚠ 표시를 원하면 `"mark": true`로 둡니다. 사용자가 이 대화에서 직접 쓴 문장 속 단어(`gufo` 같은 이름)는 다음 턴에서도 그대로 둡니다. 붙여넣은 기록, 코드 블록, 인용문 속 단어는 그 턴의 답변에서만 그대로 둡니다.

헤르메스와 오픈클로에서는 설정 화면의 드롭다운에서 `default_language`를 고를 수 있습니다. 다른 도구에서는 설정 파일에 아래처럼 언어 코드를 적으면 되며, 한국어 사용자라면 `ko`로 두는 것을 권합니다. `ko-KR` 같은 지역 표시나 `Korean`, `한국어` 같은 언어 이름도 `ko`로 읽고, 알 수 없는 값은 `en`으로 둡니다.

```json
{ "default_language": "ko" }
```

지원 언어 코드(54개): `am` (암하라어), `ar` (아랍어), `bg` (불가리아어), `bn` (벵골어), `bo` (티베트어), `cs` (체코어), `da` (덴마크어), `de` (독일어), `el` (그리스어), `en` (영어), `es` (스페인어), `fa` (페르시아어), `fi` (핀란드어), `fr` (프랑스어), `gu` (구자라트어), `he` (히브리어), `hi` (힌디어), `hu` (헝가리어), `hy` (아르메니아어), `id` (인도네시아어), `it` (이탈리아어), `ja` (일본어), `ka` (조지아어), `kk` (카자흐어), `km` (크메르어), `kn` (칸나다어), `ko` (한국어), `lo` (라오어), `ml` (말라얄람어), `mn` (몽골어), `mr` (마라티어), `ms` (말레이어), `my` (미얀마어), `ne` (네팔어), `nl` (네덜란드어), `no` (노르웨이어), `pa` (펀자브어), `pl` (폴란드어), `pt` (포르투갈어), `ro` (루마니아어), `ru` (러시아어), `si` (싱할라어), `sr` (세르비아어), `sv` (스웨덴어), `sw` (스와힐리어), `ta` (타밀어), `te` (텔루구어), `th` (태국어), `tl` (필리핀어), `tr` (터키어), `uk` (우크라이나어), `ur` (우르두어), `vi` (베트남어), `zh` (중국어).

파이, 오 마이 파이, 딥시크 하네스는 `rewrite_model`(`제공자/모델` 형식)로 다시 쓰기 모델을 정할 수 있습니다. 비워 두면 오 마이 파이는 `@smol` 역할 모델, 그다음 대화 중인 모델을 쓰고 딥시크 하네스는 활성 대화 모델을 씁니다. 딥시크 하네스에서 본문 스트림 버퍼링을 끄려면 `"stream_buffer": false`를 넣으면 됩니다.

편집한 문서·주석·문자열에 다른 문자 체계가 실수로 섞였는지 점검하려면 `"artifact_check"`를 켭니다(기본값 `"off"`). 파일은 직접 수정하지 않으며, `"log"`로 두면 모델에게 알리지 않고 `pure-language.log`에 조각만 기록하고, `"warn"`으로 두면 의도한 표기인지 확인하도록 짧은 안내를 덧붙입니다(오픈클로는 도구 안내 대신 `pure-language.log`에 기록만 남깁니다).

## 다시 쓰기 모델 고르기 (헤르메스)

헤르메스에서 섞인 문장을 고쳐 쓸 때는 플러그인 전용 보조 모델 칸 `pure_language_rewrite`를 씁니다. 따로 고르지 않으면 평소 쓰는 기본 모델을 그대로 씁니다. 이 일은 작은 모델로도 충분하므로, 싼 모델을 지정하면 비용을 줄일 수 있습니다.

**화면에서 고르기**

1. 설정의 모델 화면을 엽니다.
2. **Show auxiliary**를 눌러 보조 작업 목록을 펼칩니다.
3. `Language rewrite` 줄의 **Change**를 누르고 공급자와 모델을 고른 뒤 **Switch**를 누릅니다.

**명령으로 고르기**

```bash
hermes config set auxiliary.pure_language_rewrite.provider anthropic
hermes config set auxiliary.pure_language_rewrite.model claude-haiku-4-5
```

"알 수 없는 설정 키"라는 경고가 나와도 값은 저장되고 동작합니다. 기본 모델로 되돌리려면 `config.yaml`에서 `auxiliary.pure_language_rewrite` 항목을 지우면 됩니다.

다시 쓰기 호출은 최대 `timeout`초(기본 15초)만 기다립니다. 헤르메스는 30초가 넘는 플러그인을 끊고 60초 동안 건너뛰기 때문에, 그 전에 멈추고 규칙으로 고친 결과를 내보냅니다. 모델 호출이 두 번 잇달아 실패하거나 시간을 넘기면 2분 동안은 모델을 부르지 않고 규칙으로만 고칩니다. 한 번의 실패는 대개 GPU가 잠깐 붐빈 것이므로 다음 답변에서 다시 시도하고, 한 번이라도 성공하면 실패 횟수를 지웁니다.

다시 쓰기는 형식을 지키며 몇 줄을 고치는 짧은 일이라 생각 단계가 필요 없습니다. 그래서 이 칸은 기본으로 추론을 끕니다(`reasoning_effort: none`). 추론을 끌 수 없는 경로에서는 헤르메스가 가장 낮은 수준으로 올려 보냅니다. 추론 수준을 기본값으로 두면 추론 모델이 먼저 길게 생각합니다. 로컬 Qwen이 최고 수준(`xhigh`)으로 한 줄을 고치는 데 77초가 걸려 매번 시간 제한을 넘겼습니다. 추론을 켜고 싶다면 다음처럼 지정합니다.

```bash
hermes config set auxiliary.pure_language_rewrite.reasoning_effort low
```

작은 모델은 짧은 문장을 고치지 않고 그대로 돌려줄 때가 있습니다. 첫 답이 3초 안에 왔다면, 그대로 돌아온 문장을 섞인 단어에 표시를 붙여(`⟦Such⟧⟦ように⟧`) 한 번 더 보냅니다. 그러면 모델이 그 단어를 옮깁니다. 그래도 고쳐지지 않은 문장은 답변이 그대로 나가더라도 기록에 남깁니다(`log`를 켠 경우).

디스코드와 슬랙에서는 헤르메스가 채널의 앞선 대화(답장한 메시지, 최근 메시지, 봇의 안내문)를 사용자 메시지 위에 붙입니다. 사용자의 말은 `[New message]` 뒤만 봅니다. 앞선 대화는 답변 언어를 정하거나 허용 언어를 넓히지 않고, 답변에서 그대로 인용할 때만 예외로 둡니다.

오픈코드(v2), 코덱스, 그리고 `MessageDisplay`가 없는 구버전 클로드 코드는 답변을 바꿔치기할 수 없어서 대화 중인 모델에게 직접 다시 쓰게 합니다. 최신 클로드 코드는 `rewrite_model`(기본값 `haiku`)로 표시 전 다시 쓰기를 실행합니다.

나머지 항목과 알려야 할 동작(모델 추가 호출, 로컬 상태 파일, 선택 기록)은 [영어 안내](README.md)에 있습니다.
