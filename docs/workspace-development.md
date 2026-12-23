# 작업 공간에서 VS Code 열기

오른쪽 파일 탐색기의 브랜치 헤더에서 VS Code 버튼을 누르면 해당 체크아웃의
code-server가 그때 시작되고 새 탭에서 자동 로그인됩니다. 대화 작업 공간은 소유
프로젝트의 체크아웃을 열고, 브랜치는 자신의 체크아웃을 엽니다. 서버 시작이나 작업
공간 등록만으로 편집기가 실행되지는 않습니다.

이 기능은 **내부망 신뢰**를 전제로 하며 서버를 외부에 공개하지 않습니다. 따라서
작업 공간 실행 키(`ANA_WORKSPACE_TERMINAL_TOKEN` / `x-ana-workspace-key`)나 별도
인증 헤더 없이 터미널·명령 실행·GitHub 작업·편집기가 동작합니다. 내부망에서 ANA에
접근할 수 있는 사용자는 해당 작업 공간의 체크아웃에서 명령을 실행할 수 있으므로
신뢰할 수 있는 네트워크에만 노출하세요. 설치·시작·인증 오류는 한국어로 표시되며,
팝업이 차단되면 화면의 대체 링크로 열 수 있습니다.

## 환경과 확장

서버 이미지의 모든 프로젝트는 Node 20과 고정 버전 `code-server@4.100.0`을
사용합니다 ([버전의 Node 요구 사항](https://github.com/coder/code-server/blob/v4.100.0/package.json),
[npm 설치 의존성](https://github.com/coder/code-server/blob/v4.100.0/docs/npm.md)).
터미널과 같은 `PATH`, `HOME`, `LANG`, `LC_ALL`, `TERM` 환경을
재사용하며 ANA 서버의 비밀 환경 변수는 편집기에 전달하지 않습니다.

상태 디렉터리는 `ANA_STATE_DIR` (기본 `~/.ana`)입니다.

- 공용 확장: `code-server/extensions`. 한 편집기에서 설치한 확장을 다른 프로젝트에서도
  사용합니다. 이미 열린 다른 편집기에서는 창을 다시 로드해야 할 수 있습니다.
- 프로젝트별 데이터: `code-server/workspaces/<작업 공간 ID>/user-data`.
  동시에 실행되는 프로젝트가 데이터 디렉터리를 공유하지 않습니다.
- 공용 초기 설정: `code-server/settings.json`. 처음 실행할 때 기본값을 만들고, 새
  프로젝트의 `user-data/User/settings.json`에 한 번 복사합니다. 이후 사용자의 설정을
  덮어쓰지 않습니다. 공용 설정을 바꾸어도 기존 프로젝트에는 자동 적용되지 않습니다.
  저장소의 `.vscode/settings.json`은 VS Code의 일반 규칙대로 우선 적용됩니다.

운영자가 확장을 미리 설치하려면 서버 서비스 사용자로 다음 명령을 실행할 수 있습니다.
이 문서의 명령은 안내이며 자동 실행하지 않습니다.

```bash
docker compose exec server sh -lc 'code-server --extensions-dir "${ANA_STATE_DIR:-$HOME/.ana}/code-server/extensions" --install-extension publisher.extension'
```

## 실행 정책과 포트

같은 작업 공간은 실행 중인 편집기를 재사용합니다. 기본 동시 실행 상한은 2개이며,
새 편집기를 열어 상한을 넘길 때 가장 오래 사용되지 않은 편집기를 종료합니다.
이 교체는 활성 연결이 있는 편집기도 종료할 수 있으므로 필요한 만큼 상한을 늘리세요.
실행 중인 브라우저의 TCP/WebSocket 연결이 있으면 유휴 종료하지 않으며, 마지막으로
연결을 관측하거나 열기를 요청한 뒤 기본 1800초가 지나면 종료합니다. Linux의
`/proc/net/tcp{,6}`을 15초 간격으로 확인하며, 연결 상태를 읽을 수 없으면 편집기를
보존합니다. 작업 공간 삭제와 ANA 서버 종료 시 프로세스 그룹을 종료·회수합니다.
편집기를 종료해도 체크아웃, 확장, 프로젝트별 설정은 지우지 않습니다.

선택 설정은 `.env.example`에 있습니다.

```dotenv
ANA_CODE_SERVER_MAX_INSTANCES=2
ANA_CODE_SERVER_IDLE_SECONDS=1800
ANA_CODE_SERVER_PORT_START=8320
ANA_CODE_SERVER_PORT_END=8339
```

기본 포트는 서버 서비스에서 호스트로 게시되는 `8320~8339`입니다. 범위를 변경하면
Compose의 게시 포트도 함께 조정해야 합니다. 브라우저가 ANA에 접속한 호스트명으로
그 포트에 직접 접속하므로 LAN에서도 해당 포트에 도달할 수 있어야 합니다.
이 직접 연결은 HTTP이므로 신뢰하는 네트워크에서 사용하고 외부 공개 시 TLS를
종료하는 프록시 구성이 별도로 필요합니다. HTTPS 페이지에서는 브라우저 정책에 따라
HTTP 폼 제출 확인이 표시되거나 차단될 수 있습니다.

## 실행 API와 일회용 자동 로그인

`POST /workspaces/{id}/development/code-server`는 인증 헤더 없이 본문 없이 호출할 수
있고 빈 `{}`도 허용합니다. 포트가 준비되면 `{"url": "ANA 서버의 절대 실행 URL"}`을
반환합니다. 개발 API 전반(명령 설정 저장, 프로세스 실행, GitHub 조회·작업, 터미널
WebSocket)도 키나 헤더를 요구하지 않으며, `GET /workspaces/{id}/development`의
`terminal_enabled`는 이전 클라이언트 호환을 위해 항상 `true`입니다.

실행 URL은 `GET /workspaces/{id}/development/code-server/launch?token=...`이며
120초 동안 한 번만 사용할 수 있습니다. 이 일회용 토큰은 code-server 비밀번호를
브라우저에 전달하기 위한 자체 메커니즘이며 작업 공간 실행 키와는 다릅니다.
응답 HTML은 동일 호스트의 편집기 포트에 `/login?to=/` POST 폼을 제출하고,
JavaScript를 끈 환경에서는 제출 버튼을 제공합니다. 임의 비밀번호는 프로세스의
`PASSWORD` 환경과 이 일회용 HTML에서만 전달하며 URL, 명령 인자, 로그, API JSON에
넣지 않습니다. 로그인 후 code-server의 세션 쿠키를 사용합니다. 응답은 저장을 금지하고
referrer를 보내지 않습니다. 만료·소비·종료된 편집기의 링크는 버튼으로 다시 발급받으세요.

## 운영자가 반영하기

최신 코드를 받은 뒤 운영자가 원하는 시점에 저장소 루트에서 실행합니다. 데이터와
볼륨을 삭제하지 않으며 `down`이나 볼륨 삭제 옵션은 필요하지 않습니다.

```bash
docker compose build server
docker compose up -d --no-deps server
docker compose exec server code-server --version
docker compose ps server
```

서버 재생성 중 연결과 실행 중 작업은 중단되므로 먼저 작업을 마치세요. 이후 파일
탐색기 버튼으로 새 탭 로그인, 실제 체크아웃 경로, 다른 프로젝트의 공용 확장을
확인하세요. 설치 오류(503)가 나면 이미지 재빌드 여부와 상태 볼륨 권한을 확인합니다.
