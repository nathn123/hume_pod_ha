---
title: App weigh-in is a separate measurement; do not use it as ground truth
author: Nathan
date: 2026-12-17
branch: fix/body-pod-2-native-bia
id: l-daa56573
scope: repo
status: active
src: agent
touches:
  - docs/APK_ALGORITHM_FINDINGS.md
---

The Hume app weigh-in lands 60-120 s after the captured session and reports a different weight (89.3 vs 89.15 kg), so it is a THIRD measurement, not a replay of the captured df frames. Our two real readings (08:09 at 88.75 kg: fat 23.2/TBW 50.0/ICW 32.1/ECW 17.9 and 15:21 at 89.15 kg: 21.4/51.4/32.7/18.7) bracket the app's 22.8/51.0/32.5/18.5 on every metric. Never treat an app readout as ground truth for a captured frame unless the weights match, and never fit algorithm constants to it.
