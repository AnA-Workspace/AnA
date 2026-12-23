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

서버 이미지는 시스템 Node 20과 고정 버전 `code-server 4.100.0`을 사용합니다.
code-server는 [공식 standalone 배포본](https://github.com/coder/code-server/releases/tag/v4.100.0)의
번들 Node 20.19.0과 미리 빌드된 네이티브 모듈로 실행됩니다. 다른 CLI는 기존처럼
시스템 Node를 사용합니다. 설치기는 Debian 아키텍처 `amd64`와 `arm64`만 허용하며
다른 아키텍처에서는 npm 설치로 우회하지 않고 오류를 냅니다.
실행 파일은 `/usr/local/lib/code-server-4.100.0/bin/code-server`이고
`/usr/local/bin/code-server` 심볼릭 링크로 기존 `PATH` 조회를 유지합니다.
터미널과 같은 `PATH`, `HOME`, `LANG`, `LC_ALL`, `TERM` 환경을
재사용하며 ANA 서버의 비밀 환경 변수는 편집기에 전달하지 않습니다.

### 설치 오류 진단과 검증 근거 (2026-12-23 UTC)

- 확인한 [4.100.0 소스 리비전](https://github.com/coder/code-server/tree/d0e20d514d247470f110d48573d15604b141b81b)은
  `d0e20d514d247470f110d48573d15604b141b81b`입니다.
  [npm tarball](https://registry.npmjs.org/code-server/-/code-server-4.100.0.tgz)을
  [레지스트리 메타데이터](https://registry.npmjs.org/code-server/4.100.0)의 SHA-512 SRI
  `sha512-7D5nTg9XsLUpO49leS0EfnwQvin5bQ6s/aUQFCPncA5a9WMhc2K+NR/gFbd9g84v72UNj57Wcd557IlEnFenSg==`와
  대조했습니다. 실제 tarball의 `postinstall.sh`는 권한 검사 후 `lib/vscode`,
  `lib/vscode/extensions`에서 각각 `npm install --unsafe-perm --omit=dev`를 실행합니다.
  tarball에는 lockfile이 없고 VS Code 의존성에 버전 범위가 포함되어 있습니다.
- 보고된 `TAR_ENTRY_ERROR ENOENT`와 마지막 `node-abi` 디렉터리 오류는 이 중첩
  npm 설치의 파일 추출/설치 단계 실패입니다. 해당 스크립트에 성공/실패 npm 스텁을
  넣은 격리 실행으로 작업 경로·인자와 실패 시 일반 네이티브 의존성 안내가 출력됨을
  확인했습니다. 이 안내와 deprecated 경고만으로 컴파일러 누락을 단정할 수 없습니다.
  원래 빌드의 전체 npm debug 로그가 없어 최초 디렉터리 소실 원인(경쟁, 파일시스템 등)은
  확정하지 않았습니다. 이번 수정은 중첩 npm 해석·추출·컴파일 자체를 없앱니다.
- [당시 npm 요구 사항](https://github.com/coder/code-server/blob/d0e20d514d247470f110d48573d15604b141b81b/docs/npm.md)은
  Node 20을 사용합니다. 요청된 [현재 npm 문서](https://github.com/coder/code-server/blob/main/docs/npm.md)도
  확인했으며, 조사 당시 리비전은
  [751866207549b7ba49ae5a9145fb56ae07bf2ea7](https://github.com/coder/code-server/blob/751866207549b7ba49ae5a9145fb56ae07bf2ea7/docs/npm.md)입니다.
  현재 문서의 Node 24 요구 사항을 이 고정 버전에 적용하지 않았습니다.
- 두 공식 Linux tarball을 HTTPS로 받아 계산한 SHA-256을
  `apps/server/install-code-server.sh`에 고정했습니다. 릴리스 자산 목록에 별도 체크섬이나
  서명 파일이 없고 GitHub API의 `digest`도 `null`이므로 게시자가 서명한 체크섬으로
  검증했다는 의미는 아닙니다. 다운로드 후 해시가 다르면 압축 해제 전에 실패합니다.
- [당시 standalone 안내](https://github.com/coder/code-server/blob/d0e20d514d247470f110d48573d15604b141b81b/docs/install.md#standalone-releases)는
  번들 Node/모듈과 GLIBC 2.28·GLIBCXX 3.4.21 이상을 명시합니다. 실제 두 tarball의 ELF
  버전 문자열 검사는 최대 GLIBC 2.28·GLIBCXX **3.4.22**를 확인했습니다.
  Node와 주요 네이티브 모듈의 ELF 아키텍처도 각 대상과 일치합니다.
  검증 환경은 GLIBC 2.41·GLIBCXX 3.4.33이며 실제 이미지 빌드는 실행하지 않았습니다.
- 비특권 사용자 임시 prefix 설치에서 해시·심볼릭 링크·4.100.0 버전 확인,
  번들 Node 20.19.0 실행, node-pty/spdlog/watcher 로드와 PTY 셸 출력을 확인했습니다.
  같은 CLI 인자로 임시 loopback 편집기를 띄워 healthz, 로그인 리다이렉트, 비밀번호 POST,
  인증 후 workbench HTML을 확인하고 프로세스 그룹을 회수했습니다. arm64는 아티팩트
  정적 검사만 했으며 실제 실행하지 않았습니다. 브라우저 확장 설치와 Docker 빌드는 미검증입니다.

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
