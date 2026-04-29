# SYSTEM AUDIT - Steam Recommender

Audit date: 2026-04-02  
Source: direct reading of `recommender.py`, `steam_fetcher.py`, `store_fetcher.py`,
`main.py`, and real samples from `data/*.json`.

---

## 1. Data collected (steam_fetcher + store_fetcher)

### 1.1 `data/steam_games.json`

Real origin: `steam_fetcher.build_game_dataset()` using
`get_owned_games()`, `get_recently_played()`, `get_app_details()`,
`get_store_page_metadata()`, and `get_player_achievements()`.

Fields documented from code + 3 real entries:

| Field | Type / range | Exact source | Used in algorithm | Missing / null handling |
|---|---|---|---|---|
| `appid` | int | `GetOwnedGames` (`appid`) | Key for all pipelines | Should always exist |
| `name` | str | `appdetails.name` or `GetOwnedGames.name` | UI + explanations | Fallback to owned list name |
| `playtime_hours` | float >=0 | `playtime_forever/60` | Base profile, decay, retomar candidates | Can be 0.0 |
| `playtime_2weeks_hours` | float >=0 | `playtime_2weeks/60` | Trend vector + sub-profile detection | Can be 0.0 |
| `genres` | list[str] | `appdetails.genres[].description` | Profile, filters, seeds | Can be `[]` |
| `categories` | list[str] | `appdetails.categories[].description` | UI, filters (not direct scoring) | Can be `[]` |
| `tags` | list[str] | `store_page` tags or SteamSpy | Affinity + subprofile + explanations | `[]` if parsing fails |
| `tag_source` | str | `"store_page"` or `"steamspy"` | Diagnostics, migration | Can be `""` |
| `library_tags_version` | int | `LIBRARY_TAGS_VERSION` | Migration / refresh | Missing on older data |
| `developers` | list[str] | `appdetails.developers` | UI | `[]` |
| `publishers` | list[str] | `appdetails.publishers` | UI | `[]` |
| `price_usd` | float | `price_overview.final/100` | UI (not used in retomar) | 0.0 if missing |
| `is_free` | bool | `appdetails.is_free` | UI / filters | Default `False` if missing |
| `metacritic` | int or null | `appdetails.metacritic.score` | Retomar scoring and seeds | null -> neutral median in retomar |
| `recommendations` | int | `appdetails.recommendations.total` | Popularity (comprar) | Can be 0 |
| `release_date` | str | `appdetails.release_date.date` | UI | Can be `""` |
| `short_desc` | str | `appdetails.short_description` | UI | Can be `""` |
| `header_image` | str (URL) | `appdetails.header_image` | UI | Can be `""` |
| `platforms` | dict | `appdetails.platforms` | UI | Can be `{}` |
| `dlc` | list[int] | `appdetails.dlc` | UI (DLCs) | Can be `[]` |
| `last_played` | int or null | `GetRecentlyPlayedGames.last_played` | Decay | null if missing |
| `achievements_unlocked` | int | `GetPlayerAchievements` | Base profile boost | Only if `playtime_hours >= 1.5` |
| `achievements_total` | int | `GetPlayerAchievements` | Base profile boost | Only if `playtime_hours >= 1.5` |
| `achievement_ratio` | float 0..1 | `unlocked/total` | Base profile boost | Only if `playtime_hours >= 1.5` |

Notes:
- If `playtime_hours < 1.5`, achievement fields are removed.
- If store page tags are suspicious, SteamSpy tags are used.
- `get_app_details()` returns `tags = genres`, but these are not used; dataset tags are store page / SteamSpy.

Real samples (first 3 entries):
- The Binding of Isaac: Rebirth - store page tags, `achievement_ratio` ~0.8876.
- Yu-Gi-Oh! Duel Links - noisy tags (includes unrelated tags), `is_free` true.
- Revolution Idle - Early Access in tags, `recommendations` 0.

---

### 1.2 `data/store_catalog.json`

Real origin: `store_fetcher.fetch_store_catalog()` in 3 phases.

Fields documented:

| Field | Type / range | Exact source | Used in algorithm | Missing / null handling |
|---|---|---|---|---|
| `appid` | int | Candidate pool IDs | Key | Should always exist |
| `name` | str | `appdetails.name` | UI + explanation | Can be `""` |
| `genres` | list[str] | `appdetails.genres` | Affinity if no tags | Can be `[]` |
| `categories` | list[str] | `appdetails.categories` | Filters + `should_skip_purchase_candidate` | Can be `[]` |
| `tags` | list[str] | store page popular tags | Affinity + subprofile + explanations | Can be `[]` |
| `tag_source` | str | `"store_page"` | Diagnostics | Always `"store_page"` |
| `tag_parser_version` | int | `STORE_CATALOG_VERSION` (4) | Refresh validation | Missing on older data |
| `in_curated_list` | bool | `IStoreService/GetAppList` | Diagnostics | False if list not fetched |
| `developers` | list[str] | `appdetails.developers` | UI | `[]` |
| `publishers` | list[str] | `appdetails.publishers` | UI | `[]` |
| `price_usd` | float | `price_overview.final/100` | UI | 0.0 if missing |
| `price_original_usd` | float | `price_overview.initial/100` | UI | 0.0 if missing |
| `discount_pct` | int | `price_overview.discount_percent` | Bonus | 0 if missing |
| `is_free` | bool | `appdetails.is_free` | UI / filters | False if missing |
| `metacritic` | int or null | `appdetails.metacritic.score` | Quality | null -> fallback |
| `recommendations` | int | `appdetails.recommendations.total` | Popularity | Can be 0 |
| `review_score` | float 0..100 | store page HTML regex | Quality | 0.0 if missing |
| `review_score_desc` | str | `/appreviews` | Quality filter | `""` if missing |
| `review_total` | int | store page or appreviews | Quality / confidence | 0 if missing |
| `total_positive` | int | `/appreviews` | Diagnostics | 0 if missing |
| `total_negative` | int | `/appreviews` | Diagnostics | 0 if missing |
| `content_type` | str | `appdetails.type` | Quality filter | `""` if missing |
| `release_date` | str | `appdetails.release_date` | UI | `""` |
| `short_desc` | str | `appdetails.short_description` | UI | `""` |
| `header_image` | str | `appdetails.header_image` | UI | `""` |
| `platforms` | dict | `appdetails.platforms` | UI | `{}` |

Real samples (first 3 entries):
- World War Z, Days Gone, Wartales, all with store page tags and valid review_score_desc.

---

### 1.3 Other user data files

#### `data/ratings.json`

Source: `main.py -> save_rating()`

Structure:
```json
{
  "appid": { "rating": float, "comment": "string" }
}
```

Usage:
- `build_ratings_profile()`
- `user_rating_score()`
- NDCG evaluation
- Store seeds (`_build_store_fetch_inputs`)

Missing handling:
- If file missing or invalid, ratings dict is `{}`.

#### `data/recomm_profile.json`

Source: `main.py -> save_recomm_profile()`

Structure:
```json
{ "profile": "balanced|relax|explore|value|custom", "weights": [int,int,int,int], "half_life_months": float }
```

Usage:
- Loaded in `main._get_half_life()` and used in `run_recommender()` / `run_recommender_library()`
- If missing, half-life defaults to `12.0`.

#### `data/feedback_profile.json`

Source: `recommender.save_feedback_signal()` (via `main._record_feedback`)

Structure and usage are documented in Section 5.

---

## 2. User profile construction (recommender.py)

### `compute_decay_weight(game, half_life_months)`

```py
lam = ln(2) / (half_life_months * _SECONDS_PER_MONTH)

# 1) If played in last 2 weeks
recent = playtime_2weeks_hours
total = max(playtime_hours, 1.0)
return min(1.0 + recent / total, 2.5)

# 2) If last_played exists
seconds_ago = now - last_played
return exp(-lam * max(seconds_ago, 0))

# 3) If no recent data
if hours > 100: assumed = 18
elif hours > 20: assumed = 24
else: assumed = 30
return exp(-lam * assumed * _SECONDS_PER_MONTH)
```

### `build_user_profile_with_decay(games, half_life_months, use_achievement_boost)`

```py
effective = hours * decay_weight * (1 + achievement_ratio * ACHIEVEMENT_BOOST_K)
```

- Uses tags (`tags` or `genres`).
- Normalizes by max and discards tags < 1% of max.
- Returns `{tag: weight_0_1}`.

### `build_ratings_profile(games, ratings)`

Mapping:
```py
{1: -1.0, 2: -0.5, 3: 0.0, 4: 0.6, 5: 1.0}
```
With confidence:
```py
confidence = 0.3 + abs(signal) * 0.7
delta = signal * confidence * (1 - abs(current) * 0.3)
current = clamp(current + delta, -1, 1)
```
Normalizes by max absolute value. Returns [-1, +1].

### `build_effective_profile(games, ratings, feedback_adjustments, half_life_months)`

```py
played = [g for g in games if playtime_hours > 2] or games
base_profile = build_user_profile_with_decay(played)
ratings_profile = build_ratings_profile(games, ratings)

val = base * w_base + ratings * w_ratings + feedback * w_feedback
```

Weights:
```py
PROFILE_WEIGHTS = {"base": 0.50, "ratings": 0.30, "feedback": 0.20}
```

Discards noise if `abs(val) < 0.02`. Returns un-normalized values.

### `get_suppressed_tags(effective_profile)`

`SUPPRESSED_TAG_THRESHOLD = -0.4`  
Tags with value <= -0.4 are considered suppressed.

### `compute_engagement_weight()` / `achievement_ratio`

[UNCLEAR] There is no `compute_engagement_weight` function in the current code.

---

## 3. Retomar mode algorithm (`recommend(..., mode="retomar")`)

### 3.1 Candidates

Exact conditions:

```py
max_hours = RETOMAR_MAX_HOURS_MANUAL_SUB (10.0) if manual subprofile
           RETOMAR_MAX_HOURS (2.0) otherwise

if playtime_hours > max_hours: exclude
if candidate_appids != None and appid not in set: exclude
if subprofile active:
    core_matches, _ = sub_profile_core_stats(game, sub_tags)
    if core_matches < SUB_PROFILE_CORE_MATCH_MIN (1): exclude
```

### 3.2 Exact formula

Components:
- `aff = tag_overlap(_labels(game), effective_profile)`
- `rat = user_rating_score(...)` -> can be None
- `mc = metacritic/100 if metacritic else neutral_mc`
- `tend = trend_score(...)`
- subprofile:
  - `sub_match = sub_profile_match_score(...)`
  - `core_matches, noncore_matches = sub_profile_core_stats(...)`

Base weights:
```py
w1, w2, w3, w4 = PROFILES[profile]
```

Renormalization if `rat is None`:
```py
denom = (1 - w2) if w2 < 1 else 1.0
w1_e = w1/denom
w2_e = 0.0
w3_e = w3/denom
w4_e = w4/denom
```

Raw score:
```py
score_raw =
    aff*w1_e
  + (rat or 0)*w2_e
  + mc*w3_e
  + tend*w4_e
  + sub_match*sub_weight
  + core_matches*core_weight
  + noncore_matches*noncore_weight
```

Subprofile weights:
- Auto:
  - `SUB_PROFILE_MATCH_WEIGHT = 0.10`
  - `SUB_PROFILE_CORE_MATCH_WEIGHT = 0.22`
  - `SUB_PROFILE_NONCORE_MATCH_WEIGHT = 0.10`
- Manual:
  - `SUB_PROFILE_MATCH_WEIGHT_MANUAL = 0.18`
  - `SUB_PROFILE_CORE_MATCH_WEIGHT_MANUAL = 0.32`
  - `SUB_PROFILE_NONCORE_MATCH_WEIGHT_MANUAL = 0.16`

### 3.3 Final normalization

```py
score = score_raw / max(score_raws)
score_pct = round(score * 100)
```

### 3.4 `score_breakdown` (retomar)

Includes:
- `affinity`, `rating`, `metacritic`, `trend`
- `sub_profile`, `sub_profile_core`, `sub_profile_noncore`
- `top_matching_tags` (core first)
- `score_raw`, `score_normalized`
- `similar_rated_game` (`_find_similar_rated`)

### 3.5 `meta`

```json
{
  "total_library": <len(owned_games)>,
  "candidates": <len(candidates)>,
  "returned": <min(n, len(scored))>,
  "active_sub_profile": <name|None>,
  "active_sub_label": <label|None>,
  "active_sub_tags": <list>,
  "candidate_hours_limit": <2.0 or 10.0>
}
```

### 3.6 `completion_bonus`

[UNCLEAR] There is no `completion_bonus` in retomar.

---

## 4. Comprar mode algorithm (`recommend(..., mode="comprar")`)

### 4.1 Catalog sources and combination

`store_fetcher.fetch_store_catalog()`:

**Phase 1 (pool):**
- Curated App List (`IStoreService/GetAppList`) -> `curated_ids`
- Featured Categories (`/api/featuredcategories`)
- Featured (`/api/featured`)
- Top Sellers (`search/results?filter=topsellers`, optional)
- Specials (`search/results?specials=1`, optional)
- User tag search (`search/results?tags=tagid`, using `tagdata` resolver)
- Genre search (tag IDs fallback when no usertags)
- New releases (`search/results?filter=popularnew`)
- More Like This (scrape `recommended/morelike/app/{seed}`)

**70/30 selection:**
- 70% "similar" (More Like This)
- 30% "discover" (everything else)
- hard cap: 520 candidates

**Extra filter:**
If `seed_core_tags` exists, requires overlap with `page_tags[:5]`:
```py
if not set(page_tags[:5]) & seed_core_set: filter out
```

**Phase 2 (quality filters, in order):**
1. `curated_ids` (if available) -> drop if not in list.
2. `appdetails`:
   - `type != game` -> drop
   - DLC categories -> drop
   - name patterns (packs, soundtrack, etc.) -> drop
   - `recommendations < 500` -> drop
   - `price < 2` and not free -> drop
   - adult-only genres -> drop
   - asset flip patterns -> drop
3. Store page:
   - `review_total >= 100` and `review_score < 70` -> drop
4. Review summary:
   - if `total_reviews >= 10` and `review_score_desc` not in `VALID_REVIEW_SCORES` -> drop
5. `low-confidence`:
   - if no tags, no metacritic, no review_score, and `recommendations < 5000` -> drop

### 4.2 Pre-scoring

Only if:
```py
aff = tag_overlap(...) >= PURCHASE_MIN_AFFINITY (0.18)
```

Base score:
```py
base =
    aff*w1_e
  + (rat or 0)*w2_e
  + qual*w3_e
  + trend*w4_e
  + sub_match*sub_weight
  + core_matches*core_weight
  + noncore_matches*noncore_weight
```

### 4.3 Greedy selection

For each candidate (ordered by `_base` desc):

**Variety**
```py
recently = last 12 labels (3 games x 4 tags)
variety = 0.85 if overlaps with recently else 1.0
```

**Bonuses / penalties**
```py
discount_bonus = min(discount_pct/100 * 0.05, 0.05)
popularity_bonus = popularity_score * 0.05
dislike_penalty = disliked_label_penalty * 0.30
ignored_penalty = ignored_label_penalty * 0.35
```

**Suppressed tag penalty**
```py
has_suppressed = labels ∩ suppressed_tags != ∅
score_raw = base_score * 0.5 if has_suppressed
```

**Final base score**
```py
base_score = entry["_base"] * variety + popularity_bonus + discount_bonus
             - dislike_penalty - ignored_penalty
```

### 4.4 Batch normalization

```py
score = score_raw / max(score_raws)
score_pct = round(score * 100)
```

### 4.5 `score_breakdown` (comprar)

Includes:
- `affinity`, `rating`, `metacritic`, `trend`
- `sub_profile`, `sub_profile_core`, `sub_profile_noncore`
- `variety`, `discount`, `dislike`, `ignored`, `suppressed_tag_penalty`
- `top_matching_tags`, `similar_rated_game`
- `score_raw`, `score_normalized`

### 4.6 `meta`

```json
{
  "total_catalog": <len(store_catalog)>,
  "candidates_scored": <len(pre)>,
  "returned": <len(result)>,
  "active_sub_profile": <name|None>,
  "active_sub_label": <label|None>,
  "active_sub_tags": <list>
}
```

---

## 5. Implicit feedback

### Actions that generate signals

In `main.py`:

| Action | Signal | Reason |
|---|---:|---|
| Rating >= 4 | +1.0 | `rating_high` |
| Rating <= 2 | -0.7 | `rating_low` |
| Open Steam | +0.3 | `opened_store` |
| Add to list | +0.6 | `added_to_list` |
| Hide game | -0.4 | `hidden` |
| Not interested | -0.8 | `not_interested` |

### `feedback_profile.json` structure

```json
{
  "tag_adjustments": { "Tag": float },
  "game_signals": {
    "appid": { "signal": float, "reason": "string", "timestamp": "YYYY-MM-DD", "tags": [string] }
  },
  "version": 1
}
```

### How it applies in next cycle

`recommender.load_feedback_profile()` -> `build_effective_profile()`  
Feedback adjustment is 20% of the effective profile.
If `game_signals` include tags, `load_feedback_profile()` rebuilds
`tag_adjustments` using exponential decay by timestamp.

### Exact formula (`apply_feedback`)

```py
adjustment = signal * (1 - abs(current) * 0.3)
current = clamp(current + adjustment, -1, 1)
```

Decay applied in `load_feedback_profile()`:
```py
decay = exp(-ln(2) * age_days / FEEDBACK_HALF_LIFE_DAYS)
```
Default `FEEDBACK_HALF_LIFE_DAYS = 180`.

---

## 6. Critical helper functions

### `tag_overlap(game_labels, user_profile)`

```py
overlap = sum(user_profile[tag] for tag in game_labels)
max_possible = sum(top N values of user_profile), N = len(game_labels)
return overlap / max_possible
```

### `_labels()` vs `_informative_labels()`

- `_labels(game)` -> `game.tags` if present, else `game.genres`.
- `_informative_labels(game)` -> filters `GENERIC_RATING_LABELS` and `BLOCKED_MATCH_TAGS`.  
  If empty, returns original labels.

### `GENERIC_RATING_LABELS` (full list)

```
Singleplayer, Multiplayer, Indie, Action, Adventure, RPG,
Strategy, Simulation, Casual, Free to Play, 2D, 3D,
Open World, Story Rich, Atmospheric, Co-op, Online Co-Op,
Early Access, Great Soundtrack, Third Person, First-Person,
Controller, Mouse only, Keyboard Only, Touch-Friendly,
Split Screen, Local Multiplayer, Local Co-Op,
Remote Play Together, Remote Play on Phone, Remote Play on Tablet,
Remote Play on TV, Family Friendly, Linear
```

### `BLOCKED_MATCH_TAGS`

```
Controller, Replay Value, Family Friendly, Linear, VR
```

### `purchase_quality_score()`

```py
if metacritic: return mc/100, "metacritic"
elif review_score > 0:
    evidence = max(review_total, recommendations)
    confidence = min(max(log10(evidence+1)-2,0)/3,1)
    fallback_factor = 0.45 + 0.25*confidence
    return (review_score/100)*fallback_factor, "review_score"
else:
    return 0.25, "default"
```

### `_find_similar_rated()`

- Only ratings >= 4.
- Shared tag weight:
  - tag core in target game = +2.0
  - tag non-core = +0.5
  - if also core in other game = +0.5 extra
- Returns `{name, rating, shared_tags}` with top 5 tags.

### `generate_reason_text()` (case order)

1. Suppressed tag -> explicit penalty text.
2. Strong affinity `aff > 0.65`.
3. Strong trend `trend_raw > 0.5`.
4. High metacritic `>= 85` with mid affinity.
5. Fallback.

---

## 7. Numeric constants in `recommender.py`

| Constant | Value | What it controls | Used in |
|---|---:|---|---|
| `_SECONDS_PER_MONTH` | 2629800 | Decay conversion | `compute_decay_weight` |
| `ACHIEVEMENT_BOOST_K` | 0.35 | Achievement boost max | `build_user_profile_with_decay` |
| `PROFILE_WEIGHTS.base` | 0.50 | Base profile weight | `build_effective_profile` |
| `PROFILE_WEIGHTS.ratings` | 0.30 | Ratings weight | `build_effective_profile` |
| `PROFILE_WEIGHTS.feedback` | 0.20 | Feedback weight | `build_effective_profile` |
| `SUPPRESSED_TAG_THRESHOLD` | -0.4 | Suppressed tag threshold | `get_suppressed_tags` |
| `SUPPRESSED_TAG_PENALTY` | 0.5 | Comprar penalty | `recommend(comprar)` |
| `FEEDBACK_HALF_LIFE_DAYS` | 180 | Feedback decay half-life | `load_feedback_profile` |
| `FEEDBACK_WEIGHT` | 0.35 | [LEGACY] | Not used in current scoring |
| `FEEDBACK_NEGATIVE_EXCLUDE` | -0.5 | [LEGACY] | Not used in current scoring |
| `PROFILES.balanced` | (0.40,0.30,0.15,0.15) | Weights w1..w4 | `recommend` |
| `PROFILES.relax` | (0.50,0.35,0.05,0.10) | Weights w1..w4 | `recommend` |
| `PROFILES.explore` | (0.15,0.10,0.25,0.50) | Weights w1..w4 | `recommend` |
| `PROFILES.value` | (0.35,0.30,0.20,0.15) | Weights w1..w4 | `recommend` |
| `DEFAULT_SUB_PROFILE_COUNT` | 5 | K initial | `build_dynamic_sub_profiles` |
| `MIN_SUB_PROFILE_COUNT` | 4 | Minimum to persist | `get_sub_profiles` |
| `SUB_PROFILE_MIN_SHARE` | 0.30 | Active subprofile threshold | `detect_active_sub_profile` |
| `SUB_PROFILE_BOOST` | 0.12 | Auto boost | `apply_sub_profile_bias` |
| `SUB_PROFILE_BOOST_MANUAL` | 0.35 | Manual boost | `apply_sub_profile_bias` |
| `SUB_PROFILE_MIN_BASE_GAMES` | 6 | Minimum base games | `build_dynamic_sub_profiles` |
| `SUB_PROFILE_MIN_CLUSTER_SIZE` | 2 | Minimum cluster size | `build_dynamic_sub_profiles` |
| `SUB_PROFILE_CORE_TAGS` | 5 | Core tags per game | `build_dynamic_sub_profiles` |
| `SUB_PROFILE_TAGS_OUTPUT` | 8 | Tags per subprofile | `build_dynamic_sub_profiles` |
| `SUB_PROFILE_MATCH_WEIGHT` | 0.10 | Auto subprofile weight | `recommend` |
| `SUB_PROFILE_MATCH_WEIGHT_MANUAL` | 0.18 | Manual subprofile weight | `recommend` |
| `SUB_PROFILE_CORE_MATCH_MIN` | 1 | Minimum core matches | `recommend` |
| `SUB_PROFILE_CORE_MATCH_WEIGHT` | 0.22 | Auto core weight | `recommend` |
| `SUB_PROFILE_CORE_MATCH_WEIGHT_MANUAL` | 0.32 | Manual core weight | `recommend` |
| `SUB_PROFILE_NONCORE_MATCH_WEIGHT` | 0.10 | Auto noncore weight | `recommend` |
| `SUB_PROFILE_NONCORE_MATCH_WEIGHT_MANUAL` | 0.16 | Manual noncore weight | `recommend` |
| `RETOMAR_MAX_HOURS` | 2.0 | Retomar candidate cap | `recommend` |
| `RETOMAR_MAX_HOURS_MANUAL_SUB` | 10.0 | Retomar cap (manual) | `recommend` |
| `PURCHASE_POPULARITY_BONUS_WEIGHT` | 0.05 | Popularity bonus | `recommend(comprar)` |
| `PURCHASE_DISCOUNT_BONUS_MAX` | 0.05 | Discount bonus max | `recommend(comprar)` |
| `PURCHASE_VARIETY_PENALTY` | 0.85 | Variety penalty | `recommend(comprar)` |
| `PURCHASE_MIN_AFFINITY` | 0.18 | Affinity threshold | `recommend(comprar)` |
| `DISLIKED_LABEL_MAX_SCORE` | 0.58 | Disliked threshold | `disliked_label_penalty` |
| `DISLIKED_LABEL_MIN_SUPPORT` | 2 | Minimum support | `disliked_label_penalty` |
| `DISLIKED_LABEL_PENALTY_WEIGHT` | 0.30 | Penalty weight | `recommend(comprar)` |
| `IGNORED_LABEL_PENALTY_WEIGHT` | 0.35 | Penalty weight | `recommend(comprar)` |
| `LOW_CONFIDENCE_RECOMMENDATIONS` | 5000 | Low confidence cut | `should_skip_purchase_candidate` |
| `_NDCG_RELEVANCE` | {5:1,4:0.75,3:0.25,2:0,1:0} | NDCG mapping | `evaluate_ndcg` |

---

## 8. Gaps and issues detected

1. **Noisy tags in feedback (historical data)**  
   `feedback_profile.json` can still contain legacy HTML-like tag strings.
   Current code sanitizes and rebuilds adjustments, but old data may need
   a one-time clean or refresh.

2. **Core-tag filter in store_fetcher can reduce diversity**  
   The requirement `page_tags[:5] ∩ seed_core_tags != ∅` is strong.  
   It can explain repetitive catalogs when seeds are stable.

3. **Fields collected but not used in scoring**  
   Examples: `price_usd` in retomar, `categories` and `platforms` in both modes.

4. **`completion_bonus` does not exist**  
   If documentation mentions it, the code does not implement it.

5. **Usertag resolver reliability**  
   `_resolve_tag_id()` uses `tagdata` and can return non-JSON responses.
   This is handled (returns None), but can reduce candidate diversity if
   tag IDs fail to resolve.

6. **Doc mismatch check (quick scan)**  
   A scan for `completion_bonus` / `compute_engagement_weight` in `CLAUDE.md` did not find
   those items. No explicit mismatch detected there.

---

## EXECUTIVE SUMMARY

- The system is a weighted hybrid with two modes: retomar and comprar.
- Effective profile blends history with decay (50%), ratings (30%), feedback (20%).
- Dynamic sub-profiles exist, persist, and affect both candidates and scoring.
- Comprar uses a 3-phase cascade with aggressive quality filters.
- Core tags (top 5) are used explicitly in subprofiles and store filtering.
- Feedback decays by timestamp (half-life 180 days) when tagged signals exist.
- Final normalization is always relative to max score in the batch.
- Affinity uses `tag_overlap`, not cosine similarity.

**Top problems**
- Core-tag filter can make catalogs repetitive.
- Noisy tags can leak into feedback (legacy data).
- User tag resolution failures can collapse to genre fallback.
- Some fields are collected but unused in scoring.
- `completion_bonus` is not implemented though referenced in discussions.

**Current strengths**
- Clear cascade in store catalog with quality logging.
- Dynamic subprofiles with persistence.
- Detailed explanations and score breakdowns.
- NDCG evaluation implemented.
- Core + non-core tag weighting improves relevance.
