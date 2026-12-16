# UMI pilot plan

Barcelona, 4 weeks, spring 2027, once the prototype works.

## What we want to achieve

Prove three things before we produce 600 Clips: riders keep using UMI after the first week, the map changes how they ride, and someone pays (a rider, an employer or the city).

## User target

- **40 riders**: 20 bike or e-bike commuters with a Clip, 15 Bicing or e-scooter riders with the phone only, 5 runners.
- **About 1 h 15 per rider**: 30 min onboarding, a 2-min question in the app each week, a 30-min exit interview. They ride as usual.
- **1 partner** (a city district, a campus or an employer): 2–3 people, about 3 h 30 each over 8 weeks.

## Feedback we collect

- Each week, in the app: "Did UMI make you change your route or your time?"
- At the end: "How would you feel if you could no longer use UMI?" (very / somewhat / not disappointed)
- Price: we offer a real pre-order at €99.
- The partner: "Which decision would you take with this data?"

## KPIs we measure

| KPI | How |
| --- | --- |
| Activation | first ride uploaded within 7 days |
| Retention | still riding with UMI in week 4 (3+ rides a week) |
| Value | changed their route or time at least once |
| "Very disappointed" | exit survey (Sean Ellis test) |
| Pre-orders | paid pre-orders at €99 |
| Clip kept | Clip still used in week 4 (Clip group) |
| Data quality | potholes confirmed on the ground; air vs official stations |
| Partner | agrees to a paid pilot |

Activation, retention and data quality come from the backend (uploads received over MQTT); the rest from the app and the interviews.

## Stop or scale

| | Scale | Fix and rerun | Stop or pivot |
| --- | --- | --- | --- |
| Retention week 4 | ≥ 60 % | 40–60 % | < 40 % |
| "Very disappointed" | ≥ 40 % | 25–40 % | < 25 % |
| Pre-orders | ≥ 25 % | 10–25 % | < 10 % |
| Clip kept | ≥ 50 % | 30–50 % | < 30 %: go phone-first |
| Data quality | ≥ 80 % potholes right | 60–80 % | < 60 %: the map is not reliable |

- **Success**: the first three are green and the partner agrees to a paid pilot. Then we launch the 600 pre-order campaign.
- **Fix**: one KPI in the middle band → change that part and run another 4 weeks with new riders.
- **Failure**: at most 2 failed cycles. If 2 of the first 3 KPIs are still red after the second cycle, we pivot: the map alone on the phone, a €49 Clip paid by employers, or fleets only.

With 40 people, one rider is 2.5 %: these thresholds give a direction, not a statistic.
