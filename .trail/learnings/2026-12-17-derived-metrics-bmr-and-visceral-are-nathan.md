---
title: "Derived metrics: BMR and visceral are firmware constants, body age takes BMI"
author: Nathan
date: 2026-12-17
branch: fix/body-pod-2-native-bia
id: l-c0519b99
scope: repo
status: active
src: agent
touches:
  - custom_components/hume_pod/bia.py
---

BMR = trunc(370 + 2.16 * FFM_0.1kg) at libbh5 0x2ce18 (Katch-McArdle, truncated - do not round). Visceral fat is a literal 9 stored at 0x2cd08, not a BMI index; libsl's calcu_vfal0..3 belong to the LFBody family and are not on this path. CalculateUtil.calcuteBodyAge takes BMI as its first argument, not body fat: age-5 + (22-bmi)*10/7 above 22, (bmi-22)*50/29 below, clamped to [age-8, age+5], +0.005 then truncate. It saturates at the floor for BMI > ~24.1, so it is validated on a single app datapoint.
