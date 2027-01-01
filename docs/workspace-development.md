# 작업 공간 개발 기능

코드는 ANA 웹의 내장 편집기에서 수정합니다. 편집 기능, 지원 언어와 미지원 범위는
[웹 편집기 문서](web-ide.md)를 참고하세요. 별도 편집기 서버인 code-server를 설치하거나
실행하는 기능은 제거되었습니다.

터미널, 등록 명령과 미리보기, Git·GitHub 작업은 그대로 사용할 수 있습니다.

## 접근 범위

이 기능은 **내부망 신뢰**를 전제로 하며 서버를 외부에 공개하지 않습니다. 개발 API와
터미널 WebSocket은 작업 공간 실행 키나 별도 인증 헤더를 요구하지 않습니다. 내부망에서
ANA에 접근할 수 있는 사용자는 해당 작업 공간의 체크아웃에서 명령을 실행할 수 있으므로
신뢰할 수 있는 네트워크에만 노출하세요.

`GET /workspaces/{id}/development`의 `terminal_enabled`는 이전 클라이언트 호환을 위해
항상 `true`입니다.

## 미리보기 포트

등록 명령에 포트를 지정하면 ANA가 `PORT`와 `HOST=0.0.0.0` 환경 변수를 전달합니다.
사용할 수 있는 포트는 `8300~8319`이며 Compose가 같은 번호로 호스트에 게시합니다.

## 기존 code-server 데이터

ANA는 이전에 저장된 데이터를 읽거나 옮기거나 지우지 않습니다.

- 설정과 확장: 상태 디렉터리(`ANA_STATE_DIR`, 기본 `~/.ana`)의 `code-server/`에 그대로
  남습니다. Compose 배포에서는 `ana_state` 볼륨에 있습니다.
- 테마 캐시 등 브라우저에만 저장된 상태: 해당 브라우저에 남습니다.
- 작업 공간 파일과 저장소의 `.vscode/`: 변경하지 않습니다.

기존 설정과 확장은 내장 편집기에 자동으로 적용되지 않습니다.

`.env`에 남아 있는 `ANA_CODE_SERVER_*` 값은 더 이상 사용하지 않습니다. 그대로 두어도
동작에 영향이 없습니다.

제거된 `/workspaces/{id}/development/code-server`와 그 하위 경로는 404를 반환합니다.

## 운영자가 반영하기

서버를 다시 만들면 열려 있는 code-server, 터미널, 등록 명령과 실행 중인 에이전트 작업이
중단됩니다. 먼저 **code-server 탭의 저장하지 않은 파일을 저장**하고 진행 중인 작업을
마치세요.

기존 편집기 데이터를 따로 보관하려면 반영 전에 복사합니다. code-server를 사용한 적이
없으면 원본이 없다는 오류가 나며, 이 단계는 건너뛰어도 됩니다.

```bash
docker compose cp server:/home/ana/.ana/code-server "$HOME/ana-code-server-backup"
```

저장소 루트에서 서버와 웹을 함께 반영합니다. 한쪽만 반영하면 이전 웹 화면의 편집기
버튼이 404 오류를 표시할 수 있습니다. `down`이나 볼륨 삭제 옵션은 필요하지 않습니다.

```bash
docker compose build server web
docker compose up -d --no-deps server web
```

반영 후 확인합니다.

```bash
docker compose ps server web
curl -fsS http://localhost:8100/healthz
docker compose port server 8300
docker compose exec server sh -c '! command -v code-server'
```

마지막 명령은 아무것도 출력하지 않고 성공해야 합니다. 이후 웹에서 파일 편집·저장,
터미널, Git 변경 목록과 등록 명령의 미리보기를 확인하세요.
