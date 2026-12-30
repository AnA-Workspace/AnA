# Agent Relay 진행 상태

채팅 상단의 위임 작업 표시를 누르거나 키보드로 포커스하면 작업별 상태를
볼 수 있다. 방향키로 작업을 선택하고 Enter/Space로 작업 화면을 연다.
Escape는 목록을 닫고 표시 버튼으로 포커스를 돌린다. 입력 대기는 실패와
별도로 집계하며 먼저 표시한다. 화면이 없는 저장 기록에는 열기 동작을 제공하지 않는다.

| 상태 | 근거 |
| --- | --- |
| 실행 대기 / 선행 작업 대기 | 실행 슬롯 / 아직 끝나지 않은 의존 작업을 기다리는 스케줄러 |
| 작업 공간 준비 중 | 라우팅 및 작업 공간 준비 시작 |
| 실행 중 / 요구사항 반영 중 | 실제 워커 실행 시작 / 리드가 요구사항 변경 |
| 입력 대기 | 프로젝트 조정자가 워커 질문의 답변을 기다림 |
| 검증 중 / 검증 재시도 | 지정된 검증 실행 / 실패한 검증 뒤 워커 재실행 |
| 통합 준비 중 / 통합 준비 완료 | 브랜치 준비 시작 / 준비 결과가 ready 또는 empty |
| 통합 완료 / 조사 완료 | 브랜치 통합 상태 / 읽기 전용 결과 수락 |
| 실패 / 취소됨 / 중단됨 | 실행·검증·준비·통합 오류 / 취소 기록 / 서버 재시작 복구 |

백분율, 남은 시간, 실행되지 않은 검증 결과는 추정하지 않는다. 예전 기록은
알려진 상태만 표시한다. 준비 결과가 없는 과거 완료 브랜치는 `완료 · 통합 대기`로
표시한다. 삭제·병합된 브랜치와 대체된 이전 할당은 기존처럼 목록에서 빠진다.
읽기 전용 작업과 브랜치 생성 전 작업은 브랜치 없이도 표시한다.

## 통합 인터페이스

- 기존 `subagent.task` 프레임에 선택 필드 `revision`, `read_only`, `needs`,
  `progress: {phase, sequence, attempt}`를 추가한다. `sequence`는 할당 ID별
  증가 순번이며 프로젝트 상태와 `workspace_task_state`의 JSON에 저장한다.
  DB 마이그레이션과 새 WebSocket 이벤트 종류는 필요하지 않다.
- `ProjectCoordinator.task_changed()`가 단계 경계를 저장하고
  `on_task_change`로 기존 러너에 전달한다. `run_routed_task(on_progress=...)`와
  `DelegationManager.on_progress`는 선택 콜백으로 기존 호출과 호환된다.
- 러너는 CLI의 종료 프레임보다 조정자의 상태를 우선한다. 검증·준비가 끝나기
  전에는 작업 완료를 내보내지 않으며, 다음 리드 턴에서도 해당 카드를 유지한다.
- 기존 `/workspaces/{id}/development/tasks`는 저장된 작업 행에 조정자 상태를
  덧씌워 질문·수정·복구·통합을 복원한다. 프롬프트·질문·출력은 응답에 추가하지 않는다.
  오래된 카드가 없는 활성 할당도 복원한다. 저장 이력 범위 밖의 종료 작업은 추가하지 않는다.
- 웹은 같은 ID의 `revision → progress.sequence → 종료 상태` 순으로 최신 스냅샷을
  선택한다. 이력의 메타데이터를 보존하며, 오래된 재생 프레임과 HTTP 응답이
  최신 소켓 상태를 덮지 못하게 한다. 메타데이터 없는 외부 CLI 작업은 기존 상태로 표시한다.
  버전 정보가 없는 과거 플래너의 재사용 ID(t1 등)는 기존 도착 순서를 유지한다.
- 입력 대기를 포함한 활성 작업은 주기적으로 새로 조회한다. 창 복귀·탭 표시 때도
  조회한다. 준비·검증 시도 횟수는 재접속해도 초기화하지 않는다.

## 검증

```bash
python -m pytest -q -m 'not db' apps/server/tests/test_relay_progress.py apps/server/tests/test_delegation.py apps/server/tests/test_project.py apps/server/tests/test_runners.py apps/server/tests/test_read_only_agents.py apps/server/tests/test_agent_profiles.py apps/server/tests/test_workspace_development.py
# Node 22.6 이상: 기존 테스트와 동일하게 TypeScript 타입 제거 기능 사용
node --test apps/web/tests/delegation.test.ts
cd apps/web
npm run lint
./node_modules/.bin/next typegen
./node_modules/.bin/tsc --noEmit
```

기존 의존성이 준비된 UI 개발 서버에 대해서만 다음 모킹 브라우저 검사를 실행한다.
새 검사는 서버 의존성의 `websockets`와 설치된 Chromium의 CDP를 사용하며 Playwright
설치가 필요하지 않다. 운영 API·DB·모델·Docker는 사용하지 않는다.

```bash
ANA_E2E_WEB=http://127.0.0.1:3294 CHROMIUM=/usr/bin/chromium python apps/web/tests/browser/test_relay_progress.py
# 기존 Playwright 환경이 있는 경우에만 기존 레이아웃 회귀 검사도 실행
ANA_E2E_WEB=http://127.0.0.1:3294 CHROMIUM=/usr/bin/chromium python apps/web/tests/browser/test_delegation_island.py
```
