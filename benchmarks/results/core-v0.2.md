# RescueMind benchmark report

- Generated (UTC): 2026-12-29T06:26:07.884Z
- RescueMind version: 0.2.0
- Cases: 12 per policy; max decisions: 80
- Scope: deterministic in-simulation ablation; identical tools and safety governor for every policy. Not a real-robot or third-party-SOTA claim.

## Aggregate

| Policy | Completed | Mission success | Mean rescue rate | Mean priority rate | Mean ticks | Mean ticks (completed) | Hazard exposures | Safety denials | Tool errors |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| heuristic | 12/12 | 100.0% | 1.000 | 1.000 | 164.33 | 164.33 | 0 | 0 | 0 |
| greedy | 11/12 | 91.7% | 0.983 | 0.991 | 217.92 | 209.27 | 0 | 0 | 0 |

## Per case

| Case | Policy | Status | Rescued | Priority rate | Ticks | Decisions | Denials | Exposures |
|---|---|---|---:|---:|---:|---:|---:|---:|
| training_ground | heuristic | completed | 3/3 | 1.000 | 86 | 26 | 0 | 0 |
| warehouse_fire | heuristic | completed | 5/5 | 1.000 | 259 | 67 | 0 | 0 |
| subway_aftershock | heuristic | completed | 4/4 | 1.000 | 167 | 49 | 0 | 0 |
| night_blackout | heuristic | completed | 4/4 | 1.000 | 133 | 41 | 0 | 0 |
| generated_standard_1 | heuristic | completed | 4/4 | 1.000 | 147 | 45 | 0 | 0 |
| generated_standard_2 | heuristic | completed | 4/4 | 1.000 | 139 | 43 | 0 | 0 |
| generated_standard_3 | heuristic | completed | 4/4 | 1.000 | 240 | 61 | 0 | 0 |
| generated_standard_4 | heuristic | completed | 4/4 | 1.000 | 159 | 46 | 0 | 0 |
| generated_standard_5 | heuristic | completed | 4/4 | 1.000 | 141 | 43 | 0 | 0 |
| generated_standard_6 | heuristic | completed | 4/4 | 1.000 | 145 | 43 | 0 | 0 |
| generated_standard_7 | heuristic | completed | 4/4 | 1.000 | 185 | 50 | 0 | 0 |
| generated_standard_8 | heuristic | completed | 4/4 | 1.000 | 171 | 46 | 0 | 0 |
| training_ground | greedy | completed | 3/3 | 1.000 | 100 | 29 | 0 | 0 |
| warehouse_fire | greedy | aborted | 4/5 | 0.889 | 313 | 80 | 0 | 0 |
| subway_aftershock | greedy | completed | 4/4 | 1.000 | 286 | 78 | 0 | 0 |
| night_blackout | greedy | completed | 4/4 | 1.000 | 262 | 75 | 0 | 0 |
| generated_standard_1 | greedy | completed | 4/4 | 1.000 | 246 | 74 | 0 | 0 |
| generated_standard_2 | greedy | completed | 4/4 | 1.000 | 179 | 55 | 0 | 0 |
| generated_standard_3 | greedy | completed | 4/4 | 1.000 | 133 | 40 | 0 | 0 |
| generated_standard_4 | greedy | completed | 4/4 | 1.000 | 256 | 75 | 0 | 0 |
| generated_standard_5 | greedy | completed | 4/4 | 1.000 | 246 | 68 | 0 | 0 |
| generated_standard_6 | greedy | completed | 4/4 | 1.000 | 175 | 52 | 0 | 0 |
| generated_standard_7 | greedy | completed | 4/4 | 1.000 | 159 | 50 | 0 | 0 |
| generated_standard_8 | greedy | completed | 4/4 | 1.000 | 260 | 71 | 0 | 0 |

## Heuristic minus greedy

- `mission_success_rate`: +0.0833
- `mean_rescue_rate`: +0.0167
- `mean_priority_rescue_rate`: +0.0093
- `mean_ticks`: -53.59
- `total_safety_denials`: +0
- `total_hazard_exposures`: +0

