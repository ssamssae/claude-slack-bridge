# claude-slack-bridge

> **합친 판이 나왔어요:** 텔레그램·슬랙·디스코드와 여러 AI를 한 프로그램에서 쓰는 [통합 브릿지](https://github.com/ssamssae/unified-bridge)를 공개했어요. 이 브릿지는 그대로 쓸 수 있어요.
>
> **0.2.0은 이 브릿지의 마지막 기능 업데이트입니다. 앞으로의 새 기능은 통합판에 들어갑니다.**

슬랙 1:1로 보낸 말이 이 컴퓨터의 Claude Code 창에 들어갑니다.
Claude Code의 답이 그 1:1로 돌아옵니다.
Claude Code가 질문을 띄우면 슬랙에 단추가 생깁니다.
1:1에 올린 사진·파일·음성도 Claude Code에 넘어갑니다.

영어 설명은 [README.md](README.md)에 있습니다.

## 필요한 것

- macOS 또는 Linux. Windows는 WSL 안에서 쓰세요.
- Python 3.10 이상
- tmux
- Claude Code
- 슬랙 워크스페이스에 앱을 만들 권한

## 5단계

1. 슬랙에서 앱을 만듭니다. Create New App, From a manifest를 고르고 이 저장소의 `slack-app-manifest.yaml`을 붙입니다. 매니페스트는 1:1, 메시지 보내기, 이모지 반응, 내가 올린 파일 읽기만 요청합니다.
2. 앱 토큰을 만듭니다. Basic Information, App-Level Tokens에서 범위를 `connections:write`로 둡니다. 토큰은 `xapp-`로 시작합니다. 봇 토큰은 앱을 워크스페이스에 설치한 뒤 나오는 `xoxb-`입니다.
3. 설치합니다.

```bash
pipx install claude-slack-bridge
```

4. 설정을 저장합니다.

```bash
claude-slack-bridge setup
```

봇 토큰과 앱 토큰은 화면에 보이지 않습니다. 슬랙에서 프로필을 열고 ⋮를 누른 뒤 멤버 ID 복사를 눌러 내 사용자 ID를 넣습니다. ID는 `U`로 시작합니다.

5. tmux 창을 두 개 엽니다. 한 창에서 Claude Code를 띄우고, 다른 창에서 브릿지를 띄웁니다.

```bash
tmux new -s claude
claude
```

```bash
claude-slack-bridge start
```

브릿지가 켜지면 한 줄이 나옵니다. 슬랙에서 앱에 1:1 글을 보내 보세요.

보낸 글에 붙는 반응의 뜻: 👀 받음, ⏳ 앞일이 끝나기를 기다림, ✅ 답함, ⚠️ 답하지 못함. ⚠️일 때는 대부분 까닭도 글로 알려 줍니다.

## 0.2.0에서 바뀐 점

- **「작업 중」 표시:** Claude Code가 답을 만드는 동안 내가 보낸 글 밑에 앱이 작업 중이라고 나옵니다. 답이 오면 사라집니다. 질문에 답하기를 기다리는 동안에는 나오지 않습니다.
- **사진·파일·음성 받기:** 1:1에 올리면 이 컴퓨터에 저장하고 그 경로를 Claude Code에 넘깁니다.
- `doctor`가 파일을 읽는 권한을 확인합니다.

0.1에서 올렸다면 슬랙 앱에 권한 하나를 더합니다. <https://api.slack.com/apps>에서 내 앱을 열고 OAuth & Permissions, Bot Token Scopes에 `files:read`를 넣은 뒤 같은 화면의 Reinstall to를 누르세요. 이 권한이 없어도 글과 「작업 중」 표시는 됩니다.

그다음 `claude-slack-bridge setup`을 한 번 더 하고, Claude Code와 브릿지를 다시 켜세요. 물을 때마다 Enter만 누르면 저장한 값을 그대로 씁니다. 질문이 떠 있는 동안 단추를 보여 주는 Claude Code 훅을 더합니다.

## 사진·파일·음성

파일 하나는 20MB까지입니다. 한 글에 여러 개를 올려도 됩니다. 하나라도 받지 못하면 그 글은 넘기지 않고 까닭을 알려 줍니다.
받은 파일은 `~/.config/claude-slack-bridge/state/files`에 나만 읽을 수 있게 저장합니다. 저절로 지우지 않으니 필요 없으면 지우세요.
음성은 소리 파일로 넘깁니다. 이 컴퓨터에 whisper-cli 같은 받아쓰기 도구가 있어야 Claude Code가 말을 알아듣습니다.
Claude Code가 파일을 읽거나 도구를 써도 되는지 물으면 슬랙에 안내가 옵니다. 답은 터미널에서 하세요. 그 창은 슬랙에 단추로 뜨지 않습니다.
슬랙에 직접 올린 파일만 받습니다. 구글 드라이브처럼 다른 곳에 있는 파일은 내려받아서 올리세요.

## 「작업 중」 표시 끄기

```bash
SLACK_BRIDGE_TYPING=0 claude-slack-bridge start
```

## 질문 카드 단추

Claude Code가 번호가 있는 질문을 띄우면 브릿지가 그 보기를 슬랙 단추로 올립니다.
단추를 누르면 브릿지가 그 번호를 Claude Code 창에 넣습니다.
화면에 떠 있는 질문이 바뀌었으면 단추는 글자를 넣지 않습니다.
여러 개를 고르는 질문과 직접 입력하는 줄에는 단추가 없습니다. 그 질문은 터미널에서 답하세요.
단추를 끄려면 빈 파일 `~/.claude/state/slack-approval-buttons.off` 를 만드세요. 파일을 지우면 다시 켜집니다.

## 터미널에 직접 친 대화

선택입니다. 봇에게 1:1을 한 번 보내면 그 방이 기억되고, 터미널에 직접 친 대화도 그 1:1에 올라옵니다.
끄려면 빈 파일 `~/.claude/state/slack-mirror.off`를 만드세요. 다시 켜려면 그 파일을 지우세요.

## 텔레그램 브릿지와 같이 쓰기

같은 `claude` tmux 세션에 텔레그램 브릿지를 같이 띄울 수 있습니다. 둘은 한 창에 번갈아 입력합니다.

## 막힐 때

`claude-slack-bridge doctor`가 한 줄에 하나씩 ✅ 또는 ❌를 냅니다. ❌ 문장은 아래와 같습니다.

| 나온 문장 | 같은 문장 |
| --- | --- |
| ❌ 설정 없음. 고치기: claude-slack-bridge setup | ❌ 설정 없음. 고치기: claude-slack-bridge setup |
| ❌ 설정 폴더 권한은 0700, 설정 파일과 토큰 파일 권한은 0600이어야 합니다. 고치기: chmod 700 ~/.config/claude-slack-bridge && chmod 600 ~/.config/claude-slack-bridge/config.json ~/.config/claude-slack-bridge/tokens.json | ❌ 설정 폴더 권한은 0700, 설정 파일과 토큰 파일 권한은 0600이어야 합니다. 고치기: chmod 700 ~/.config/claude-slack-bridge && chmod 600 ~/.config/claude-slack-bridge/config.json ~/.config/claude-slack-bridge/tokens.json |
| ❌ 토큰 꼴이 아닙니다. 고치기: claude-slack-bridge setup | ❌ 토큰 꼴이 아닙니다. 고치기: claude-slack-bridge setup |
| ❌ 슬랙 인증에 실패했습니다. 고치기: claude-slack-bridge setup | ❌ 슬랙 인증에 실패했습니다. 고치기: claude-slack-bridge setup |
| ❌ 사진·파일·음성을 받는 권한(files:read)이 없습니다. 글은 그대로 됩니다. 고치기: api.slack.com/apps → 내 앱 → OAuth & Permissions → Bot Token Scopes에 files:read를 넣고 같은 화면의 Reinstall to를 누르세요 | ❌ 사진·파일·음성을 받는 권한(files:read)이 없습니다. 글은 그대로 됩니다. 고치기: api.slack.com/apps → 내 앱 → OAuth & Permissions → Bot Token Scopes에 files:read를 넣고 같은 화면의 Reinstall to를 누르세요 |
| ❌ 소켓 모드 연결을 열지 못했습니다. 고치기: 앱 토큰에 connections:write 권한을 넣고 claude-slack-bridge setup | ❌ 소켓 모드 연결을 열지 못했습니다. 고치기: 앱 토큰에 connections:write 권한을 넣고 claude-slack-bridge setup |
| ❌ tmux가 없습니다. 고치기: tmux를 설치하세요 | ❌ tmux가 없습니다. 고치기: tmux를 설치하세요 |
| ❌ tmux 세션 claude가 없습니다. 고치기: tmux new -s claude | ❌ tmux 세션 claude가 없습니다. 고치기: tmux new -s claude |
| ❌ 그 창에 Claude Code 화면이 없습니다. 고치기: 그 세션 안에서 claude를 실행하세요 | ❌ 그 창에 Claude Code 화면이 없습니다. 고치기: 그 세션 안에서 claude를 실행하세요 |
| ❌ Claude Code 훅(세션·질문)이 등록되지 않았습니다. 고치기: claude-slack-bridge setup | ❌ Claude Code 훅(세션·질문)이 등록되지 않았습니다. 고치기: claude-slack-bridge setup |
| ❌ 세션 파일이 최근 24시간 안에 갱신되지 않았습니다. 고치기: tmux 세션에서 claude를 다시 시작하세요 | ❌ 세션 파일이 최근 24시간 안에 갱신되지 않았습니다. 고치기: tmux 세션에서 claude를 다시 시작하세요 |
| ❌ claude-telegram-bridge 버전이 0.14.29 이상이 아닙니다. 고치기: pip install 'claude-telegram-bridge>=0.14.29' | ❌ claude-telegram-bridge 버전이 0.14.29 이상이 아닙니다. 고치기: pip install 'claude-telegram-bridge>=0.14.29' |
| ❌ slack_sdk 버전이 3.51 이상이 아닙니다. 고치기: pip install 'slack_sdk>=3.51,<4' | ❌ slack_sdk 버전이 3.51 이상이 아닙니다. 고치기: pip install 'slack_sdk>=3.51,<4' |

언어는 시스템 로캘이 한국어이거나 `doctor --lang ko`이면 한국어입니다. 그 밖에는 영어입니다. `doctor --lang en`으로 영어를 고정할 수 있습니다.

## 보안

토큰 파일 권한은 0600입니다. 설정 폴더 권한은 0700입니다.
허락한 슬랙 사용자만 브릿지를 움직일 수 있습니다.
허락 목록이 비어 있으면 브릿지는 시작을 거부합니다.
브릿지는 토큰과 소켓 주소를 화면에 찍지 않습니다.

## 지우는 법

```bash
pipx uninstall claude-slack-bridge
rm -rf ~/.config/claude-slack-bridge
```

Claude Code 훅 두 개(`claude-telegram-bridge-session-start.sh`, `claude-askq-sidecar.sh`)는 텔레그램 브릿지와 같이 씁니다. 텔레그램 브릿지를 아직 쓰면 그대로 두세요.
텔레그램 브릿지도 쓰지 않으면 `~/.claude/settings.json`에서 그 두 항목만 지우세요.
setup이 설정 파일을 바꿨다면 같은 폴더에 백업 파일이 있습니다.

## 라이선스

MIT. 저작권 2026 Kang Daejong. 전문은 [LICENSE](LICENSE)입니다.
