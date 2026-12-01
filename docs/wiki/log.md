# Wiki Log

## 2026-12-01 | bounded advisor bindings (v0.19.1)
The advisor guard's process-wide session/subagent bindings now expire after 24 hours and are capped at 4,096 per kind per profile (active pins may temporarily exceed that cap; release trims it), with in-flight children pinned and old set-style bindings migrated on reload. No settings, tool schema or 300-second advisor budget changed.

## 2026-12-01 | always-on routing policy (v0.19.0)

The plugin registers a bounded `model-router.routing-policy` system prompt section for every profile; its content re-checks the current routing setting for each new session, so a routing toggle needs no plugin reload and a disabled profile renders no section. The section carries the direct-Main threshold, delegation criteria and required-review rule; delegated children skip it and the full policy remains the bundled skill. Cores without the section API keep the skill-only behavior. No settings, schema or storage change.

## 2026-11-29 | public-package hygiene (v0.18.2)

Removed internal development plans, a local profile audit snapshot, internal handoff notes and environment-specific test paths from the public package at this commit. Earlier public commits remain in history unchanged. No runtime, settings, timeout or storage behavior changed.

## 2026-11-28 | task-slots (v0.18.1)
- 사용자지정 슬롯을 삭제하면 각 프로필의 그 슬롯 시간 제한도 함께 지운다. 같은 ID를 다시 정의해도 이전 제한을 물려받지 않는다. 정의 저장 뒤 제한 삭제가 실패하면 `partial`로 보고하고, 다음 사용자지정 슬롯 저장이 남은 제한을 먼저 지운다.
- 운영 반영 후 v0.18.0 동작 확인: 재시작 뒤 모든 슬롯 7200초, 모든 로컬 프로필 준비 완료, Desktop 설정 화면 정상(사용자 확인).

## 2026-11-28 | task-slots, total-runtime-limits
- v0.18에서 Heavy/Light 구분을 제거했다. 설정하지 않은 슬롯은 Main 모델과 2시간(7200초) 기본값을 쓴다. 슬롯의 `0`은 그 슬롯만 제한 없음이고 일반·프로필 위임의 기본값은 별도로 `0`이다.
- 설정은 schema 5, 시간 파일은 schema 3, 내장 슬롯별 예비 모델 블록은 schema 2다. `coding_route`는 설정 조회만 지원하며 이전 프로세스 작업은 조회·조인할 수 없다. 필수 계획·검수는 모델이 아니라 목적 이름으로 구분한다.
- v0.17 설치는 모든 프로필의 파일을 먼저 갱신하고 `scripts/migrate_to_v018.py`로 변경을 미리 확인한 뒤 `--apply`를 실행한다. 기존 모델과 제한을 보존할 수 없으면 쓰지 않는다. Desktop과 게이트웨이는 운영자가 직접 재시작한다.

## 2026-11-17 | task-slots
- 사용자 결정: 작업 모델을 Heavy/Light 상속이 아니라 슬롯마다 직접 지정한다. 예비 모델도 처음부터 슬롯별이다. `설계 · 간단`은 슬롯으로 두지 않는다. 라우팅 켜기/끄기는 화면에서 빼고 저장된 값만 유지한다. 운영자 추가 슬롯(최대 4개)은 다음 단계다.
- 처음 범위는 소스와 격리 검증이었고, 이후 사용자 승인으로 v0.11.0 커밋과 로컬 설치까지 진행한다. 태그·GitHub 릴리스·카탈로그 고정은 포함하지 않는다.
- 커밋 검수에서 상태 응답이 Hermes CLI 출력 한도(48,000자)를 넘는 것이 확인되어(실제 다중 프로필에서 50,866자) 상태를 나눠 읽도록 고쳤다.

## 2026-11-17 | model-selection
- 사용자 요청: 설정 화면의 모델 선택 UI/UX 개선. 공급자·모델·강도 자유 입력을 호스트 모델 메뉴와 강도 선택으로 바꾸고 ID 직접 입력은 접힌 영역에 남긴다. 이번 범위는 소스와 격리 검증이며 커밋·릴리스·설치는 포함하지 않는다.
- 모델 선택이 저장된 추론 강도를 바꾸지 않는 원칙, 불러온 프로필 기준의 읽기 전용 목록 조회 경계, 값 기반 key 재마운트 함정을 기록.

## 2026-10-26 | skill-policy-ownership
- 사용자 승인: 독립 호환본 재생성을 제거하고 11개 기존 프로필 배포·GitHub 공개·공식 카탈로그 갱신을 진행한다.
- 정책은 플러그인 내장본으로 통일하고 설정 저장은 독립 파일을 생성·열람·삭제하지 않는다. 설정 CAS와 구 계획의 쓰기 전 거부를 유지한다.

## 2026-10-16 | direct-main-default
- 사용자 요청: 메인이 금방 끝낼 작은 수정은 coding route 구현 자식에 위임하지 않고, 유효한 실작업 두 개 이상으로 병렬화할 가치가 있을 때만 일반 위임을 사용한다.
- 문맥 전달/시작/조정 비용과 실제 이득을 비교하고 억지 분할·테스트/빌드로 숫자 부풀리기를 금지한다. 필수 Heavy·독립 검수와 고위험 판단은 유지하며 단일 필수 검수를 구현 위임의 구실로 삼지 않는다.
- 배포는 기존 설치별 시각 설계 Main 소유권·추가 handoff 지침을 보존하고, 설정·자격 증명·활성화 변경 및 실행 중 세션 재시작과 구분한다.

## 2026-10-13 | native-plugin-settings-placement
- 사용자 요청: 모델 및 라우팅 설정을 메인 사이드바에서 설정 → 플러그인으로 옮기고 운영·GitHub·카탈로그 업데이트까지 수행한다.
- 기존 페이지/컨텍스트/저장 계약과 프로필별 모델·라우팅·폴백·시간 설정을 보존한다. 실제 native 메뉴 관찰과 원격 카탈로그 병합은 소스 테스트/설치와 별도로 확인한다.

## 2026-10-11 | retired-tirith-startup-compatibility
- 현재 Hermes에서 제거된 Tirith의 필수 import 때문에 라우팅 자식이 모델/도구 이전에 실패하는 호환성 경계를 기록.
- 정확한 optional 모듈 누락만 허용하고 legacy initializer·다른 실패 전파를 유지한다. 로컬 설치·공개 릴리스·공식 카탈로그 SHA 갱신은 별개로 실제 검증한다.

## 2026-10-10 | fast-inheritance-review-boundaries
- 실제 요청 모델/extra_body 덮어쓰기와 활성 런타임의 일치, TTL/cap 정리 후에도 생성 문맥의 정확한 child 증거로 정제 유지, Fast job의 legacy attempt downgrade 거부 경계를 보완.
- 실제 native sync/async dispatch와 SDK MockTransport 검증을 강화. provider의 실제 처리 등급·과금 검증과 설치/활성화는 별도의 증거로 유지한다.
- 추가 검수에서 legacy snapshot 존재조회 오류가 부재로 축약되는 경계를 확인. 실제 부재와 metadata 권한/I/O 실패를 분리하고 adapter 준비·observer 증거가 생성되기 전에 거부하는 회귀를 추가.

## 2026-10-10 | session-fast-inheritance
- 사용자 요청: 부모 세션의 Fast 선택을 기본 위임과 코드 라우팅 모두에 상속하고, 기존 설치 프로필 전체에 공통 코드를 적용한다. 설치는 별도 실제 검증/독립 검수 후 진행하며 모델·폴백·시간 제한·활성화 설정은 보존한다.
- 불변 부모 승인·원본 bounded 만료·실제 지원 endpoint별 요청 적용·비-OpenAI 폴백 정제, native 복귀 알림과 실제 응답 성공의 구분을 기록. 요청 wire 검증과 실제 제공자 처리/과금은 서로 다른 증거다.

## 2026-10-04 | minute-input-role-budgets
- 사용자 요청: 푸시 전 화면 시간 단위를 분으로 바꾸고 Light/Heavy 라우팅 시간을 각각 입력한다. 푸시는 보류했다.
- 기존 단일 값의 양 역할 상속·읽기/설치 시 무변경, 실제 변경만 schema 2 기록, 이전 payload의 분리 값 덮어쓰기 거부, 원래 초 값 보존과 분 변환 오차·overflow 방지, 역할별 실제 예산 선택을 기록. 설치/저장 성공은 별도 실제 증거로 확인한다.

## 2026-10-04 | scoped-section-saves
- 사용자 요청: 전체 시간 제한을 다른 옵션처럼 복수 프로필에 적용하며, 시간·모델·라우팅도 폴백처럼 독립적으로 저장한다.
- 기본 대상 선택과 일회 복사 의도, 대상별 고정 revision/CAS, 개별 저장의 타 섹션 초안·라우팅 membership/skills 격리 원칙을 기록. 설치와 실제 저장 검증은 별도의 실행 증거로 판단한다.

## 2026-10-04 | total-runtime-limits
- 사용자 요청: 일반 native 서브 에이전트와 Heavy/Light 라우팅 작업 각각에 플러그인 소유 전체 실행 시간 옵션을 둔다. `child_timeout_seconds` 상속/편집은 요청이 아니며 기존 native 무진행 제한을 보존한다.
- 프로필별 별도 파일·단일 저장 계획 CAS, per-child 실제 running time·소유권을 확인한 native 중지 요청과 실제 종료의 구분, 라우팅 0/긴 예산과 공통 fallback deadline을 기록. 설치/실행 성공은 실제 검증 증거와 별도로 판단한다.

## 2026-10-02 | routing-primary-targets
- 활성 체크 목록은 여러 프로필을 켜지만 Heavy/Light는 source 하나만 저장하던 계약과 사용자 일괄 적용 기대의 불일치를 확인.
- 경로 복사 대상과 활성 상태를 분리하고, 모델-only 재저장의 암묵적 경로 덮어쓰기 방지·target별 폴백 보존·최종 상태 검증 원칙을 기록. 설치와 실제 테스트 결과는 별도 증거로 확인한다.

## 2026-10-02 | messaging-dispatch-context
- 텔레그램 후속 턴에서 native dispatcher ID는 있지만 ContextVar ID가 비어 라우팅 시작이 거부되는 경로를 재현.
- 프로필·메시징 경로가 바인딩된 호출에만 dispatcher ID를 작업 범위로 보완하는 경계와, native adoption/observer까지 동일 범위를 유지하는 테스트 원칙을 기록. 실제 설치·실행 결과는 별도 검증 증거로 판단한다.

## 2026-10-01 | single-save-and-timeout
- 사용자 요청: 미리보기를 필수 절차에서 빼고 실시간 참고 요약 + 단일 저장 버튼으로 변경. 서버 단일 계획·revision/CAS·중복 쓰기 차단은 유지.
- `body.timeout`과 SDK 세 번째 RPC 대기 인자의 서로 다른 제한, 같은 YAML을 키마다 파싱하는 지연을 조사. 정확한 bytes 비교 캐시와 반환값 복사로 외부 수정 감지를 보존한다. 실제 설치·응답 결과는 별도 검증 증거로 판단한다.

## 2026-10-01 | default-all-application-targets
- 사용자 요청: 모델·세 폴백의 초기 적용 대상을 전체 선택하며, 읽기 전용 폴백은 제외한다. 초기 체크가 복사/저장 의도가 되지 않게 유지한다.
- 사용자 확인: 라우팅 활성 상태는 전체 체크 대상이 아니며 기존 설정을 표시한다. ‘불러온 프로필만’ 의미와 수동 부분·빈 대상 보존을 문서화한다.

## 2026-10-01 | fallback-whole-page-save
- 사용자 요청으로 폴백별 동의 체크박스를 비용·동작 고지로 대체하고 메인 대화/Heavy·Light 코딩·검증/네이티브 위임 설명을 분리.
- 기존 전체 저장의 폴백 누락을 단일 계획 구성으로 수정하는 계약, 독립 대상·수정하지 않은 범위 보존·빈 대상 차단 원칙을 기록. 실제 설치/검수 완료는 별도 실행 증거로 판단한다.

## 2026-10-01 | native-background-output
- 사용자 승인: 별도 입력창 진행 UI를 폐기하고 기존 Background 상세 터미널에만 정제된 공개 활동/종료 요약을 연결한다. 아래 public-progress-ui 설계를 대체한다.
- native process 소유권, 부모/profile/runtime 고정, 공개 출력 이중 정제, 한도·실패 시 관찰만 종료하는 경계를 기록. 의미적 GO는 실행 종료와 분리한다.

## 2026-10-01 | public-progress-ui
- 입력창 위 실제 라우팅 작업의 경과 시간·최신 공개 활동 표시와 프로필/durable/runtime 부모 범위 고정을 기록.
- per-composer SDK context 부재에 따른 다중 가시 입력창 표시 억제, 완결 공개 메시지/도구 이름만 전달하는 privacy 경계, Windows atomic 인덱스 경로 길이 함정을 기록. 설치와 live 검증은 별도의 증거로 판단한다.

## 2026-10-01 | routed-resume-lineage
- `subagent` source만으로 메인 세션 재개 탐색에서 제외되지 않는 Hermes 호환성 함정을 기록. 네이티브 위임 생성 메타데이터를 첫 저장 전에 설정하고 지원되지 않는 런타임은 호출 전에 거부한다.
- 목록 표시 테스트와 재개 계보 검증을 분리하고, 실제 SessionDB 기반 부모/자식/정상 후속 대화 회귀 검증을 추가한다. 설치 hotfix와 정식 소스가 같은 내용을 유지해야 한다.

## 2026-09-29 | create
- 사용자 승인 통합 플러그인 구조와 프로필 활성화 경계를 기록.

## 2026-09-30 | fallback-boundaries
- 폴백 관리 계약(일반 대화/코딩 라우팅 분리, OFF는 두 키 모두 비움, 승인·비용 확인)과 오류 판정 원칙을 기록.
- 구독 쿼터 소진(장시간)으로 고정 모델 위임 자식이 전면 실패한 사건과 `scoped_fallback_chain` 상속 규칙을 기록. 위임 폴백 관리는 사용자 요청으로 후속 단계에 추가.
- 검증 환경 함정(테스터 인터프리터 ≠ 제품 런타임, 깊은 attempt 경로와 Windows 260자, 상속 `VIRTUAL_ENV` 오염)을 기록.

## 2026-09-30 | correction
- `fallback-boundaries`의 CLI 실패 자동 skip 지침을 폐기하고 실제 Hermes 환경에서 실패를 드러내는 검증 원칙으로 교정. 위임 null의 조건부 상속과 primary 쿨다운 의미를 명확히 함.
- 관측 훅은 실제 디렉터리 플러그인 로더 namespace와 SDK가 같은 인스턴스를 사용하는지 fake-home 통합 테스트로 입증해야 함. raw YAML 읽기만으로 관리형 overlay 또는 effective 설정을 검증했다고 보고하지 않음.

## 2026-09-30 | routed-session-visibility
- 네이티브 위임 위장 없이 실제 worker의 Background 추적, 현재 context 기반 부모/프로필 연결과 `subagent` 분류 경계를 기록.
- 대상 프로필 환경 생성 시 번들 Python의 런타임 import 경로를 복원해야 하는 함정과, 레포에 미반영된 설치 hotfix 보존 원칙을 기록.
- 기본 dry-run의 정확한 source-only 교정, 백업/CAS/독립 readback과 강제 중지의 artifact 미확정 경계를 기록. 실제 실행 기록은 private 작업 증거로 유지.

## 2026-09-30 | headless-subagent-launch
- 사용자 요청에 따라 공개 표시 접두어를 `서브 에이전트 작업:`으로 변경하되 네이티브 위임 lifecycle과 분리 유지.
- detached 작업자의 하위 실행기/adapter가 보이는 콘솔을 만드는 Windows 재현과 각 단계의 창 억제 경계를 기록.

## 2026-09-30 | readable-background
- 공개 표시용 작업명·대상 모델과 private 프롬프트/로그의 경계를 기록. 긴 ID는 기본 표시에서 제거하고 정제된 터미널 안내에 유지.
- 네이티브 process 소유권·중지·완료 계약과 표시 실패 시 재실행 금지 원칙을 유지. 별도 카드형은 stored/runtime ID·프로필 소유권 검증 뒤 분리.
