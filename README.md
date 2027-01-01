# 딱쿠폰 · TapCoupon 공개 쿠폰 피드 (`tapcoupon`)

게임 쿠폰 피드가 **2시간마다 GitHub Actions**로 자동 갱신되어 **GitHub Pages**로 공개되는 저장소입니다.
딱쿠폰 앱은 쿠폰 목록을 앱에 굽지 않고 이 JSON 피드 1개만 읽으므로, 쿠폰이 바뀌어도 **앱 업데이트·심사가 필요 없습니다**.

## 피드 주소 (공개)

| 용도 | URL |
| --- | --- |
| **앱이 읽는 피드 (JSON)** | https://power33014431-cmyk.github.io/tapcoupon/coupons.json |
| 수집 상태 (JSON) | https://power33014431-cmyk.github.io/tapcoupon/health.json |
| 사람이 보는 상태 페이지 | https://power33014431-cmyk.github.io/tapcoupon/ |
| raw 백업 (Pages 지연 시) | https://raw.githubusercontent.com/power33014431-cmyk/tapcoupon/main/public/coupons.json |

- 피드 계약: `collector/schema.json` (스키마 v1)
- 갱신 주기: 2시간마다 (`cron: "0 */2 * * *"`, UTC 정각 · 하루 12회) + Actions 탭 **Run workflow** 수동 실행
- 내용이 실제로 바뀐 경우에만 커밋합니다. 같으면 커밋이 생기지 않습니다.

## 구조

```
collector/collect_live.py      실전 자동 수집기 (표준 라이브러리만, Python 3.12)
collector/sources.json         30개 게임 ↔ 공개 출처 매핑 (기본/대체 출처·파서·호스트 지연)
collector/manual-coupons.json  사람이 원문을 확인해 보강하는 쿠폰 (현재 [] — 비어 있음)
collector/schema.json          피드 계약 (JSON Schema v1)
collector/coupons-sample.json  게임 메타데이터(이름 KO/EN·모노그램·색·카테고리·인기) 원본
public/coupons.json            앱이 읽는 피드 (Actions가 2시간마다 갱신)
public/health.json             게임·출처별 성공/실패·막힌 이유 (Actions가 2시간마다 갱신)
public/index.html              상태 안내 페이지
.github/workflows/collect-coupons.yml   2시간 크론 + 수동 실행 워크플로
```

```
공개 출처 30개 게임 (트래커·위키·뉴스 HTML/JSON)
   └─(2시간 크론, GitHub Actions)─▶ collector/collect_live.py
          fetch → parse → normalize → dedupe → 만료 계산 → 이전 피드와 병합 → 검증
          ├─▶ public/coupons.json  (앱이 읽는 피드, 스키마 v1)
          └─▶ public/health.json   (게임·출처별 성공/실패·막힌 이유)
```

## 2027-01-01 1회 실전 드라이런 결과

- **30개 게임 · 기본 출처 30곳 모두 HTTP 200 · 파싱 성공** (대체 출처 사용 0, 실패 0, 요청 30건 성공 30)
- **자동 수집 활성 코드 178개** · 코드를 가진 게임 **23/30**
  - 이번에 새로 편입한 10개 게임에서 **38개** 코드가 새로 잡힘
  - 출처가 “현재 활성 코드 없음”을 정상 확인한 게임 7개: 블루 아카이브 · 브롤스타즈 · 아크나이츠 · AFK 저니 · 프리 파이어 · 클래시 오브 클랜 · 우마무스메 프리티 더비
- 만료일이 함께 온 코드 19개(기존 15 + 세븐나이츠 키우기 3 · 라이즈 오브 킹덤즈 1), 만료일 미공개 159개
- 실행 1회 약 49초 (요청 30건, 호스트별 2.5초 간격 · `prydwen.gg`는 robots.txt `Crawl-delay: 10` 준수)
- 내용이 그대로인 재실행은 파일을 다시 쓰지 않음 (`변화 없음(유지)`) → 실제 변화가 있을 때만 커밋

## 30개 게임 분류표 (자동 수집)

분류: RPG / 서브컬처 / 캐주얼 / 스포츠 / 글로벌. 출처는 `기본 → 대체` 순. 활성 코드·확인일은 2027-01-01 드라이런 기준.

| # | 게임 (`game_id`) | 분류 | 인기 | 자동 출처 (파서 · URL) | 활성 코드 | 비고 |
| ---: | --- | --- | ---: | --- | ---: | --- |
| 1 | 쿠키런: 킹덤 (`cookierun-kingdom`) | 캐주얼 | 97 | `game_guide_html` · game.guide/cookie-run-kingdom-codes | 2 | |
| 2 | 원신 (`genshin`) | RPG | 96 | `gamizm_html` · gamizm.com/en/genshin-impact-codes → `game_guide_html` · game.guide/genshin-impact-codes | 10 | 만료일 4개 |
| 3 | 붕괴: 스타레일 (`starrail`) | RPG | 93 | `gamizm_html` · gamizm.com/en/honkai-star-rail-codes → `game_guide_html` · game.guide/honkai-star-rail-codes | 9 | |
| 4 | 로블록스 (`roblox`) | 글로벌 | 92 | `gamingroute_roblox_html` · gamingroute.com/roblox-promo-codes/ | 12 | |
| 5 | 승리의 여신: 니케 (`nikke`) | 서브컬처 | 91 | `prydwen_html` · prydwen.gg/nikke/codes → `gachafeed_html` · gachafeed.moe/nikke/codes/ | 6 | 만료일 6개 |
| 6 | 젠레스 존 제로 (`zzz`) | 서브컬처 | 90 | `gamizm_html` · gamizm.com/en/zenless-zone-zero-codes → `game_guide_html` · game.guide/zenless-zone-zero-codes | 9 | 만료일 1개 |
| 7 | EA SPORTS FC 모바일 (`fcmobile`) | 스포츠 | 89 | `gamizm_html` · gamizm.com/en/ea-sports-fc-mobile-codes | 3 | |
| 8 | 블루 아카이브 (`bluearchive`) | 서브컬처 | 88 | `game_guide_html` · game.guide/blue-archive-codes → `gachafeed_html` · gachafeed.moe/bluearchive/codes/ | 0 | 활성 0 정상 확인 |
| 9 | PUBG 모바일 (`pubgm`) | 글로벌 | 88 | `gamizm_html` · gamizm.com/en/pubg-mobile-codes | 24 | |
| 10 | 브롤스타즈 (`brawlstars`) | 캐주얼 | 87 | `brawls_wiki_html` · brawls.wiki/codes/ | 0 | 활성 0 정상 확인 (사유 메모 포함) |
| 11 | 포켓몬 GO (`pokemongo`) | 글로벌 | 86 | `gamizm_html` · gamizm.com/en/pokemon-go-codes | 2 | 만료일 2개 |
| 12 | 클래시 로얄 (`clashroyale`) | 캐주얼 | 85 | `itechguides_table_html` · itechguides.com/clash-royale-codes/ → `pockettactics_list_html` · pockettactics.com/clash-royale/codes | 8 | |
| 13 | 프리 파이어 (`freefire`) | 글로벌 | 85 | `kupon_html` · kupon.kr/en/games/free-fire | 0 | **신규 편입** · 활성 0 정상 확인 |
| 14 | 콜 오브 듀티: 모바일 (`codm`) | 글로벌 | 84 | `gamizm_html` · gamizm.com/en/call-of-duty-mobile-codes | 36 | |
| 15 | 클래시 오브 클랜 (`clashofclans`) | 캐주얼 | 84 | `gamizm_html` · gamizm.com/en/clash-of-clans-codes | 0 | **신규 편입** · 활성 0 정상 확인 |
| 16 | 탕탕특공대 (`survivor`) | 캐주얼 | 83 | `gamizm_html` · gamizm.com/en/survivorio-codes | 2 | **신규 편입** |
| 17 | 쿠키런: 오븐브레이크 (`cookierun-ovenbreak`) | 캐주얼 | 82 | `pocketgamer_ovenbreak_html` · pocketgamer.com/cookie-run-ovenbreak/coupon-codes/ | 4 | **신규 편입** · 페이지 최종 갱신 2026-12-20 (Expired 아래 제외) |
| 18 | 버섯커 키우기 (`mushroom`) | 캐주얼 | 81 | `game_guide_html` · game.guide/legend-of-mushroom-codes | 22 | **신규 편입** |
| 19 | 트릭컬 리바이브 (`trickcal`) | 서브컬처 | 80 | `gachafeed_html` · gachafeed.moe/trickcal/codes/ → `game_guide_html` · game.guide/trickcal-codes | 3 | 만료일 2개 |
| 20 | 모바일 레전드: 뱅뱅 (`mlbb`) | 글로벌 | 80 | `gamizm_html` · gamizm.com/en/mobile-legends-bang-bang-codes | 3 | |
| 21 | 아크나이츠 (`arknights`) | 서브컬처 | 79 | `gachafeed_html` · gachafeed.moe/arknights/codes/ → `game_guide_html` · game.guide/arknights-codes | 0 | 활성 0 정상 확인 |
| 22 | 명조: 워더링 웨이브 (`wuwa`) | RPG | 78 | `gamizm_html` · gamizm.com/en/wuthering-waves-codes → `game_guide_html` · game.guide/wuthering-waves-codes | 1 | |
| 23 | 라이즈 오브 킹덤즈 (`rok`) | RPG | 78 | `gamizm_html` · gamizm.com/en/rise-of-kingdoms-codes | 4 | **신규 편입** · 만료일 1개 |
| 24 | 세븐나이츠 키우기 (`sevenknights`) | RPG | 77 | `kupon_html` · kupon.kr/en/games/seven-knights-idle-adventure | 3 | **신규 편입** · 만료일 3개 (2027-09) |
| 25 | 명일방주: 엔드필드 (`endfield`) | 서브컬처 | 76 | `kupon_html` · kupon.kr/en/games/arknights-endfield | 2 | **신규 편입** |
| 26 | 우마무스메 프리티 더비 (`umamusume`) | 서브컬처 | 74 | `game_guide_html` · game.guide/umamusume-codes → `gachafeed_html` · gachafeed.moe/umamusume/codes/ | 0 | **신규 편입** · 활성 0 정상 확인 |
| 27 | 에픽세븐 (`epicseven`) | RPG | 73 | `game_guide_html` · game.guide/epic-seven-codes | 8 | |
| 28 | 서머너즈 워: 천공의 아레나 (`summonerswar`) | RPG | 72 | `game_guide_html` · game.guide/summoners-war-codes → `kupon_html` · kupon.kr/en/games/summoners-war | 1 | **신규 편입** (대체 출처 kupon.kr에는 3개) |
| 29 | AFK 저니 (`afkjourney`) | RPG | 71 | `game_guide_html` · game.guide/afk-journey-codes | 0 | 활성 0 정상 확인 |
| 30 | 브라운더스트2 (`browndust2`) | RPG | 70 | `game_guide_html` · game.guide/brown-dust-2-codes | 4 | |

- 전체 URL·파서 이름·대체 출처는 `collector/sources.json`에 있습니다.
- 파서 10종: `gamizm_html`, `game_guide_html`, `gachafeed_html`(페이지 내 JSON), `prydwen_html`(code-card), `gamingroute_roblox_html`, `itechguides_table_html`, `pockettactics_list_html`(대체), `brawls_wiki_html`, `kupon_html`(신규), `pocketgamer_ovenbreak_html`(신규)
- `kupon_html`은 kupon.kr의 **‘Active codes’ 섹션에서 공식 페이지로 확인된 카드만** 수집합니다. 같은 섹션 안 `Unconfirmed codes`(아직 확인 중) 목록은 넣지 않습니다. 활성 코드 0개 안내(“No codes you can use right now”)도 정상 상태로 기록합니다.
- 만료일이 표시된 코드는 `expires_at` + `dday`(KST 날짜 기준)가 붙고, 날짜만 공개된 출처는 그날 KST 23:59로 계산합니다. 만료가 지난 코드는 피드에서 뺍니다.
- 보상 문구는 출처 원문(영문)을 `reward_en`에 그대로 보존하고, 같은 내용을 규칙 기반 번역기 `translate_reward_to_ko(reward_en, game_id)`로 한국어 `reward_ko`에 자동으로 채웁니다(유료 API·외부 라이브러리 없이 표준 라이브러리만·100% 결정적). 게임별 공식 명칭(원석·성옥·폴리크롬·별의 소리·엘리프 등)을 쓰고, 수량은 `모라 20,000개`·`고급 모집 바우처 2장`처럼 한국어 어순으로 정리합니다. 출처가 보상을 안 적은 코드는 `reward_en`·`reward_ko` 모두 빈 문자열이고, 사전에 없는 새 문구는 깨뜨리지 않고 영문 원문을 그대로 둡니다.
- 쿠키런: 오븐브레이크는 Pocket Gamer 문서의 “The latest … coupon codes” 목록만(4개) 수집하고 그 아래 Expired 목록은 버립니다. 페이지 `Updated on` 날짜가 `source`·`checked_label`에 남으므로 오래된 날짜면 낡은 정보로 판단할 수 있습니다.

## 수동 보강 6개 게임 (자동 출처 미확보)

아래 6개는 공개 자동 출처를 확인하지 못해 자동 수집 대상에서 제외했습니다. 공식 공지·쿠폰 페이지를 눈으로 확인한 뒤 `collector/manual-coupons.json`에 넣으면 피드에 합쳐집니다(자동 수집에 이미 있는 코드는 자동 우선).

| 게임 (`game_id`) | 확인 방법 |
| --- | --- |
| 메이플스토리M (`maplestorym`) | 공식 공지·넥슨 쿠폰 페이지를 아침·저녁 눈으로 확인 |
| 던전앤파이터 모바일 (`dnfm`) | 공식 공지·넥슨 쿠폰 페이지 확인 |
| 리니지M (`lineagem`) | 공식 공지·쿠폰 페이지 확인 |
| 오딘: 발할라 라이징 (`odin`) | 공식 카페·쿠폰 페이지 확인 |
| 나이트 크로우 (`nightcrows`) | 공식 공지·쿠폰 페이지 확인 |
| 히트2 (`hit2`) | 공식 공지·쿠폰 페이지 확인 |

`collector/manual-coupons.json`에 넣는 예 (JSON 배열):

```json
[
  {
    "game_id": "maplestorym",
    "code": "EXAMPLE2027",
    "reward_ko": "다이아 500",
    "reward_en": "500 Diamonds",
    "expires_at": "2027-01-31T23:59:00+09:00",
    "source": "공식 공지 확인 2027-01-02",
    "source_url": "https://example.com/notice/1",
    "added_at": "2027-01-02"
  }
]
```

## 막혔거나 쓰지 않은 출처

| 대상 | 결과 | 처리 |
| --- | --- | --- |
| `genshin-impact.fandom.com/wiki/...` HTML | 403 | 사용 안 함 |
| `reddit.com/r/Genshin_Impact/` | 403 | 사용 안 함 |
| `royaleapi.com/free` | 403 | 사용 안 함 |
| `gamecodefuz.com`, `couponwang.com` (오븐브레이크) | 403 | 사용 안 함 |
| `prydwen.gg` 짧은 간격 연속 요청 | 403 (robots `Crawl-delay: 10`) | 호스트 지연 10초로 준수 |
| `prydwen.gg/afk-journey/codes` | 200이지만 `Last updated: 23/June/2026` | 묵은 목록이라 제외 |
| `pocketgamer.com/<게임>/codes/` (브롤스타즈 등) | 200이지만 게임 허브(기사 목록) | 코드 목록 아님 → 제외 |
| `game.guide/<게임>-codes` (브롤스타즈·클래시 로얄·로블록스·프리 파이어 등) | 404 | 문서 없음 |

- robots.txt는 수집 경로 전부 허용 확인(2027-01-01): gamizm.com(`/izm/` 제외) · game.guide(`/api/` 제외) · gachafeed.moe · gamingroute.com(`/wp-admin/` 제외) · pockettactics.com(`/wp-admin/` 제외) · brawls.wiki · prydwen.gg(`Crawl-delay: 10`) · pocketgamer.com(`Allow: /`) · kupon.kr(`Allow: /`; `/admin`·`/my`·`/community/write`·`/api/games/*/unverified`·`/r/`·`/api/r/`·`/out` 제외 — AI 크롤러 차단 목록에 우리 UA는 해당 없음).
- User-Agent는 `TapCouponCollector/1.0 (coupon feed updater)` 하나만 씁니다.

## 운영 규칙·한계

1. **공식 API가 없습니다.** 트래커·위키의 페이지 구조가 바뀌면 해당 파서만 고치면 됩니다(앱 업데이트 불필요). 구조가 바뀌면 파서가 `ParseError`를 내고 대체 출처로 넘어가거나 health.json에 실패가 뜹니다.
2. **로그인·캡차 뒤 페이지는 수집하지 않습니다.** robots.txt·호스트 지연(기본 2.5초, prydwen 10초)을 지키고 순차로 1건씩 요청합니다.
3. 보상은 `reward_en`(출처 영문 원문)과 `reward_ko`(규칙 기반 자동 한국어 번역)를 함께 제공합니다. `reward_ko`는 `collect_live.py`의 `translate_reward_to_ko()`가 수집 때마다 자동으로 채우며(사전은 같은 파일의 `_REWARD_UNIT_KO`·`_REWARD_PHRASE_KO`), 이전 피드에서 보존된 항목도 빠짐없이 채워집니다. 새 게임·새 아이템 문구가 나오면 두 사전에 한 줄씩 추가하면 됩니다.
4. 출처에 만료일이 없는 코드가 대부분입니다(178개 중 159개). 만료일이 없으면 `expires_at`·`dday`는 null입니다.
5. 날짜만 공개된 만료일은 KST 23:59로 보수적으로 잡습니다 — 실제 마감 시각(UTC)과 몇 시간 차이날 수 있습니다.
6. 출처가 모두 실패한 게임은 이전 피드의 코드를 그대로 보존하고 `health.json`에 실패를 기록합니다. 게임별 출처 실패는 워크플로를 실패시키지 않습니다(수집기 자체 오류·스키마 검증 실패만 실패).
7. 쿠폰은 계정당 1회·선착순 소진이 흔합니다. 앱의 “됨/안됨” 투표와 게임톡 제보로 사용자 신고를 쌓아 만료를 앞당기는 것이 다음 단계입니다.
8. 게임 로고·스크린샷·캐릭터 이미지를 쓰지 않고 색상·모노그램 배지만 씁니다.
9. GitHub은 60일간 저장소 활동이 없으면 스케줄 워크플로를 자동 비활성화할 수 있습니다. Actions 탭에서 **Run workflow**로 다시 켜거나 저장소에 커밋이 생기면 됩니다.
10. 무료 한도: 공개 저장소 Actions 표준 러너는 무료. 2시간 크론 = 하루 12회 × 약 1분(월 360분 내외).

## 로컬 실행·수동 실행

```bash
python3 collector/collect_live.py                                    # 기본: collector/coupons-live.json + health.json
python3 collector/collect_live.py --out public/coupons.json --health public/health.json --manual collector/manual-coupons.json
python3 collector/collect_live.py --cache-dir .cache                 # 저장해 둔 <source_id>.html로 오프라인 파서 시험
```

- Actions 탭 → **collect-coupons** → **Run workflow**(main 브랜치)로 즉시 1회 수집할 수 있습니다.
- GitHub Pages 게시 설정: **Deploy from a branch → `gh-pages` / `/`** (워크플로 마지막 스텝이 `public/` 3개 파일을 `gh-pages` 로 동기화). Settings → Pages 에서 `main` / `/public` 으로 바꿔도 동작합니다.
