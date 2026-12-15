---
title: 세션 Fast 상속과 복귀 관측 경계
created: 2026-10-10
updated: 2026-11-28
type: concept
sources: [../../README.md]
---

# 세션 Fast 상속과 복귀 관측 경계

## 운영 결정

- Fast의 승인 출처는 실제 부모 세션의 선택이다. 프로필 기본값, 모델 인자나 전역 환경으로 부모 선택을 추정하지 않는다. 지원되는 네이티브 위임 요청에만 적용한다.
- 자식 시작 시점의 불변 선택을 유지한다. 이후 부모의 토글을 실행 중 자식에 소급 적용하지 않는다.
- 지원되는 OpenAI API/Codex 모델·전송·endpoint에서만 유료 Fast 옵션을 전달한다. 미지원·비-OpenAI 폴백에 남은 옵션은 관리 대상 요청에서 제거한다. Ultrafast를 다른 유료 등급으로 조용히 바꾸지 않는다.
- bounded auto/cold는 원래 부모 만료를 유지한다. 큐·중첩·폴백이 창을 새로 열지 않는다. 현재 core scalar의 읽기 전용 호환성 경계를 검증할 수 없으면 유료 창을 연장하지 않는다.
- 설치와 설정 화면 조회는 Fast를 켜거나 모델·폴백·비용 허용·시간 제한·프로필 활성화를 변경하지 않는다. 지원 hook/middleware가 필요한 기존 세션은 새 세션 또는 지원되는 프로필 reload 반영과 구분한다.

## 복귀 의미

native runtime-restored 알림은 메인 요청 경로가 복원됐다는 의미이지 정상 응답을 확인했다는 의미가 아니다. 일반 대화 복귀·backoff는 Hermes 코어가 소유한다. 플러그인은 private native 상태를 변경하거나 별도 복귀 정책·상시 감시·복귀 버튼을 만들지 않는다.

설정 화면의 예비 모델 목록은 실제 응답 모델의 증거가 아니다. 프로필 위임은 대상 프로필의 실행 정책을 쓰므로 출발 프로필의 요청 미들웨어가 해당 요청을 관측한다고 가정하지 않는다.

## 검증·운영 함정

- 실제 디렉터리 플러그인 로더 namespace와 등록 middleware가 동일한 상속 상태 인스턴스를 사용해야 한다. 별도 import의 동명이인 전역 상태를 성공으로 보고하지 않는다.
- 요청에 지정한 Fast 옵션과 실제 제공자의 처리·청구는 다르다. native middleware와 실제 SDK 직렬화 MockTransport 검증은 요청 전달 증거이며 live 과금·복귀 성공 증거가 아니다.
- 활성 agent의 모델·제공자·전송과 middleware 문맥뿐 아니라 실제 요청 model/extra_body.model도 일치해야 유료 등급을 추가한다. Codex alias는 기존 native 메타데이터가 인정하는 관계만 허용한다.
- 전역 native child 캐시의 TTL/크기 정리가 유료 옵션 정제를 해제하면 안 된다. native 생성 dispatch가 복사한 문맥에 정확한 child 계보 증거를 유지하고, stop/unload·외부 프로필·다른 child ID에 적용하지 않는다. 실제 생성 dispatch 없이 hook만 호출한 빈 캐시 테스트는 이 경계를 검증하지 못한다.

## Execution evidence

`hermes --profile <name> model-router speed-evidence --body '{"limit":20}'` reads the latest records for the selected profile. Add `child_session_id` to filter by the exact native child session. The journal stores the last 4,096 observed attempts per profile; it does not rewrite old records, the Hermes `state.db`, or `route.service_tier`. That existing field describes native child configuration, not a request rewrite.

- `parent_speed_mode` is the plugin's frozen parent setting, not a model capability. `plugin_tier` is the tier the inheritance middleware added, if any.
- `requested_service_tier` is what the plugin observes at Hermes's `llm_execution` boundary, after request middleware. `request_tier_field: omitted` means no tier/speed field was present; `null` is not an assertion of Normal. If the host or a downstream transport reissues, rewrites or intercepts the request after this boundary, those later operations are not observed here.
- `provider_served_tier` comes only from explicit returned response metadata; `null` means unavailable (including streams whose host adapter drops the tier). `served_tier_status: reported_different` records a returned tier different from the request without guessing why. Neither field is billing evidence, and `outcome: returned` is not a guarantee that Hermes accepted the response.
- `request_reason` distinguishes a normal parent, an expired window, an ineligible route, a native model/tier rejection, an unavailable resolver or parent observation, and a tier removed or changed after the inheritance decision. `native_tier_unsupported` is based on this build's native resolution for that request, not on a plugin model list.
- Provider, model and fallback state are observed per attempt. Retries or a switch to a spare can share a logical `api_request_id`; they produce separate rows. Calls that bypass `llm_execution` are absent. A target-profile child is only observed in its execution profile when that profile exposes the middleware; an origin's Fast decision is never inferred or sent across profile boundaries.
- The journal is best-effort and contains only identifiers and speed/route metadata. No prompt, response content, credential, endpoint, or failure message is recorded. An unavailable observer or a write failure must not block existing Fast inheritance, native delegation registration, or the actual model call.

관련: [[index]], [[fallback-boundaries]], [[profile-boundaries]].
