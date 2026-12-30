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

- 프로젝트별 확장: `code-server/workspaces/<작업 공간 ID>/extensions`. 설치·업데이트·삭제는
  해당 작업 공간에만 적용됩니다. 브랜치는 독립 ID를 사용하고, 대화는 기존 정책대로
  소유 프로젝트의 편집기와 설정을 사용합니다.
- 프로젝트별 데이터: `code-server/workspaces/<작업 공간 ID>/user-data`.
  동시에 실행되는 프로젝트가 데이터 디렉터리를 공유하지 않습니다.
- 공용 초기 설정: `code-server/settings.json`. 처음 실행할 때 기본값을 만들고, 새
  프로젝트의 `user-data/User/settings.json`에 한 번 복사합니다. 이후 사용자의 설정을
  덮어쓰지 않습니다. 공용 설정을 바꾸어도 기존 프로젝트에는 자동 적용되지 않습니다.
  저장소의 `.vscode/settings.json`은 VS Code의 일반 규칙대로 우선 적용됩니다.

### 기존 데이터의 초기화·이전 정책

처음 열 때 프로젝트별 `extensions`가 없으면 기존 `code-server/extensions`를 독립 복사합니다.
파일·디렉터리 심볼릭 링크는 내용을 복사하고 하드 링크를 만들지 않습니다. 복사본의
`extensions.json`과 기존 사용자 데이터의 이름 있는 프로필 `User/profiles/*/extensions.json`에서
레거시 확장을 가리키는 파일 경로를 프로젝트별 경로로 바꿉니다. 확장 목록·버전·메타데이터와
기존 `settings.json`은 유지합니다. 원래 공용 확장 디렉터리는 수정하거나 지우지 않습니다.

복사는 같은 파일시스템의 임시 디렉터리에서 완료한 뒤 이름을 바꾸어 게시합니다. 복사 실패는
편집기를 시작하지 않고 503을 반환하며 다음 실행에서 다시 시도할 수 있습니다. 이미 존재하는
프로젝트 확장 디렉터리는 비어 있어도 다시 복사하지 않으므로 삭제한 확장이 재시작 때
돌아오지 않습니다. 공용 확장이 없으면 빈 디렉터리로 한 번 초기화합니다. 공용 확장의 이후
변경은 기존 프로젝트에 동기화하지 않습니다. 초기 복사에 확장 크기만큼 추가 디스크 공간이
필요합니다. 강제 종료로 남은 `.extensions-*` 임시 디렉터리는 사용하지 않으며 자동으로
삭제하지 않습니다. 정상적인 복사 실패 때는 해당 시도의 임시 파일만 정리합니다.

운영자가 특정 프로젝트에 확장을 설치하려면 먼저 그 프로젝트의 VS Code 버튼으로 초기화한
뒤, 실제 작업 공간 ID를 넣어 서버 서비스 사용자로 실행할 수 있습니다. 다음 명령은 안내이며
자동 실행하지 않습니다. 공용 경로에 직접 설치해도 이미 초기화한 프로젝트에는 적용되지 않습니다.

```bash
docker compose exec -e WORKSPACE_ID=actual-workspace-id server sh -lc '
  project="${ANA_STATE_DIR:-$HOME/.ana}/code-server/workspaces/$WORKSPACE_ID"
  code-server --config "$project/config.yaml" --user-data-dir "$project/user-data" \
    --extensions-dir "$project/extensions" --install-extension publisher.extension
'
```

### 테마·확장 활성 상태와 브라우저 저장소

기존 서버는 이미 사용자 설정 파일을 작업 공간별로 분리했습니다. 테마 문제를 파일 경로
공유로 단정하지 않습니다. 고정 code-server 4.100.0에는 두 가지 추가 공유 경로가 있습니다.
설치된 테마 확장 자체가 공용 디렉터리에 있었고, 테마 캐시·전역 확장 비활성 목록 등은
브라우저의 origin(호스트·포트)별 global/profile IndexedDB에 저장됩니다. ANA는 종료한 편집기의
포트를 다른 프로젝트에 재사용하므로 파일 분리만으로 이 상태를 분리할 수 없습니다.

근거는 고정 리비전 `d0e20d514d247470f110d48573d15604b141b81b`의
[local-storage.diff](https://github.com/coder/code-server/blob/d0e20d514d247470f110d48573d15604b141b81b/patches/local-storage.diff),
[unique-db.diff](https://github.com/coder/code-server/blob/d0e20d514d247470f110d48573d15604b141b81b/patches/unique-db.diff)와
VS Code 1.100.0의
[storageService.ts](https://github.com/microsoft/vscode/blob/1.100.0/src/vs/workbench/services/storage/browser/storageService.ts),
[workbenchThemeService.ts](https://github.com/microsoft/vscode/blob/1.100.0/src/vs/workbench/services/themes/browser/workbenchThemeService.ts)입니다.
`local-storage.diff`는 설정 파일을 서버로 옮기지만 IndexedDB 상태는 남겨 두며,
`unique-db.diff`는 workspace DB만 구분합니다. 기존 사용자 설정이 실제로 덮어써졌다는
증거는 없습니다. 테마 캐시 충돌과 공유 테마 확장의 삭제·비활성 영향은 별개의 문제입니다.

설치기는 공식 아카이브의 SHA-256을 먼저 검증하고, 설치를 게시하기 전에
`apps/server/patch-code-server-storage.py`를 실행합니다. 대상은 설치 트리의
`lib/vscode/out/vs/code/browser/workbench/workbench.js`입니다. amd64/arm64 공식 번들의
이 파일은 모두 SHA-256
`d705b90609b5318a1daeb7fadf26c529055468ee36ec1fd9176ef2886938b4db`로 일치합니다.
패치는 버전 4.100.0, 시작 구문과 각 대상의 개수를 확인하고 다르면 설치 전에 실패합니다.
이미 패치된 파일에 재적용해도 명시적으로 실패하므로 검증된 새 아카이브에서 실행해야 합니다.

패치는 서버가 전달한 안정적인 `userDataPath`를 URL 인코딩해 저장소 이름 뒤에 붙입니다.
비밀번호·실행 토큰·일시적인 포트를 식별자로 쓰지 않습니다. global/profile/workspace
IndexedDB와 대응 BroadcastChannel, 파일·설정 캐시 DB의 변경 채널을 함께 구분합니다.
localStorage의 프로필 목록·연결, 기본 설정 캐시 표식, 테마 splash 캐시, secret provider 키도
같은 방식으로 구분합니다. 브라우저 콜백 페이지의 일회용 요청 키는 그대로 유지합니다.

기존 브라우저 DB와 localStorage는 삭제하지 않고 새 작업 공간별 이름을 사용합니다.
이전에 여러 프로젝트가 공유한 브라우저 전용 상태는 소유자를 알 수 없어 임의로 복사하지
않습니다. 기존 파일의 테마·사용자 설정과 확장 파일은 유지되지만, 브라우저에만 있던 확장
활성 선택과 사용자 프로필 연결은 처음에 다시 선택해야 할 수 있습니다. 기존 이름 있는
프로필의 파일도 보존합니다. 같은 브라우저·origin에서 다시 열면 새 상태가 유지됩니다.
다른 브라우저나 다른 origin(포트 포함)으로 옮겨 다니는 브라우저 전용 상태의 동기화는
추가하지 않습니다. OS 테마 자동 감지는 VS Code 사용자 설정의 일반 규칙을 따릅니다.

실제 Chromium 검증을 재현하려면 별도 임시 경로에서 다음 명령을 실행할 수 있습니다.
`--source`에는 체크섬을 검증해 압축을 푼 **아직 패치하지 않은** 공식 4.100.0 배포본을
지정하세요. 해당 설치를 독립 복사한 뒤 그 복사본만 패치하고, 합성 VSIX와 loopback 포트로
A/B/A/B를 같은 origin에서 실행합니다. Chromium과 Python `websockets`가 필요합니다.

```bash
python -m apps.server.tests.smoke_code_server_isolation \
  --source /tmp/code-server-4.100.0-linux-amd64 \
  --artifacts "/tmp/ana-editor-probe-$(date -u +%Y%m%dT%H%M%SZ)"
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
탐색기 버튼으로 A/B 프로젝트를 열어 A의 테마 변경·확장 설치/삭제/비활성화가 B에
영향을 주지 않는지 확인하고, 각각 다시 열어 상태가 유지되는지 확인하세요. 기존 탭은
닫고 버튼으로 다시 여세요. 설치 오류(503)가 나면 이미지 재빌드 여부와 상태 볼륨 권한을
확인합니다. 패치 대상 불일치는 설치 로그에 표시되며 임의로 검사나 체크섬을 건너뛰지 마세요.

## VS Code의 현재 편집기 내용을 채팅에 첨부

1. 프로젝트 탐색기에서 **VS Code에서 열기**를 누릅니다. 열린 편집기에서 첨부할
   파일을 활성화하고 필요한 코드만 선택합니다.
2. 같은 작업 공간의 채팅 입력창에서 **VS Code 컨텍스트 첨부**,
   **허용하고 연결 코드 받기**를 누릅니다.
3. 내용을 가져올 VS Code 창에서 명령 팔레트(`Ctrl+Shift+P` 또는
   `Cmd+Shift+P`)를 열고 **ANA: 현재 편집기 컨텍스트 보내기**를 실행합니다.
   채팅에 표시된 연결 코드를 2분 안에 입력합니다.
4. 채팅에서 **미리보기 가져오기**를 누릅니다. 상대 파일 경로는 기본 선택입니다.
   선택 영역과 각 진단은 확인란으로 추가할 수 있습니다. **VS Code 첨부 제거**는
   첨부 전체를 지웁니다. 메시지를 보내면 선택한 항목이 기존 채팅 메시지에 포함됩니다.

첨부 전 미리보기는 채팅 초안과 별개입니다. 대화를 전환하거나 새로고침하면 미리보기를
다시 가져와야 합니다. 명시적으로 보낸 내용은 다른 채팅 메시지와 동일하게 대화 기록과
에이전트 요청에 포함됩니다. 선택 영역은 주 선택 한 개를 지원하며, 저장 전 편집 내용도
포함될 수 있습니다. 줄과 열은 1부터 시작하며 끝 위치는 선택 범위에서 제외됩니다.
진단은 해당 파일에 대해 연결 시점에 VS Code가 제공한 항목입니다.

이 기능에는 편집기 확장을 포함해 새로 빌드한 ANA 서버 이미지와 대응 웹 빌드가 필요합니다.
고정 code-server 4.100.0에 포함하는 내장 확장이므로 프로젝트별 확장 폴더에 설치할
필요가 없습니다. ANA에서 연 같은 작업 공간의 VS Code 창과 Git 체크아웃을 사용합니다.
확장은 명령 실행 시에만 해당 코드서버 인스턴스의 비공개 Unix 소켓으로 연결합니다.
연결 코드와 미리보기 조회 키는 각각 한 번 쓸 수 있으며, 현재 편집기 인스턴스와 요청
대화에 묶입니다. 서버의 임시 데이터는 메모리에만 두고 만료, 취소, 편집기 종료 시
폐기합니다. 미리보기 획득 후에는 브라우저 메모리에만 남습니다.

Git 무시 규칙에 걸리는 경로, 숨김·자격증명 파일명, 심볼릭 링크와 하드링크, 중첩 Git
저장소, 작업 공간 밖의 파일은 차단합니다. 파일은 1 MiB, 선택 영역은 UTF-8 기준 8 KiB,
진단은 20개와 항목당 512바이트까지입니다. 선택 영역 및 진단의 일부 알려진 비밀값
형식도 차단하지만 모든 비밀을 식별할 수 없으므로 미리보기에서 확인하세요.
운영 환경은 기존과 같이 ANA 서버 계정과 그 계정에서 실행되는 확장을 신뢰합니다.

검증에는 대역 VS Code API를 연결한 Node 확장 호스트, 임시 Git 체크아웃과 브라우저
모의 API를 사용했습니다. 운영 이미지의 실제 VS Code 명령 활성화와 브라우저의 원격
확장 호스트 연결은 별도로 확인해야 합니다.
