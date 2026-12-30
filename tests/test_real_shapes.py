"""The shapes the real Garmin API answers with, as seen in December 2026. Every value here is invented."""

import garmin_data as g

HOUR = 3_600_000


def test_activities():
    common = {
        "startTimeLocal": "2030-01-02 07:00:00", "startTimeGMT": "2030-01-02 06:00:00",
        "eventType": {"typeId": 9, "typeKey": "uncategorized"}, "duration": 3000.0, "elapsedDuration": 3100.0,
        "averageHR": 140.0, "maxHR": 160.0, "calories": 500.0, "aerobicTrainingEffect": 3.14,
        "anaerobicTrainingEffect": 0.5, "activityTrainingLoad": 99.6, "splitSummaries": [],
        "summarizedDiveInfo": {"summarizedDiveGases": []}, "hrTimeInZone_1": 60.0, "hrTimeInZone_2": 1200.0,
        "hrTimeInZone_3": 600.0, "hrTimeInZone_4": 0.0, "hrTimeInZone_5": 0.0,
    }  # fmt: skip
    run = common | {
        "activityId": 1, "activityName": "Invented run", "activityType": {"typeId": 1, "typeKey": "running", "parentTypeId": 17},
        "distance": 10000.0, "averageSpeed": 3.333, "avgGradeAdjustedSpeed": 3.4483, "elevationGain": 50.0,
        "averageRunningCadenceInStepsPerMinute": 170.4, "avgPower": 250.0, "vO2MaxValue": 45.0,
    }  # fmt: skip
    strength = common | {
        "activityId": 2, "activityName": "Invented strength", "activityType": {"typeId": 13, "typeKey": "strength_training", "parentTypeId": 29},
        "distance": 0.0, "totalSets": 3, "summarizedExerciseSets": [{"category": "SQUAT", "reps": 10, "sets": 3}],
    }  # fmt: skip
    first, second = (g.activity_row(a) for a in g.rows_in([run, strength], "activityList"))
    assert first == {
        "id": 1, "date": "2030-01-02 07:00:00", "name": "Invented run", "type": "running", "km": 10.0,
        "duration": "0:50:00", "pace": "5:00/km", "gap": "4:50/km", "avg_hr": 140, "max_hr": 160, "cadence": 170,
        "ascent_m": 50, "power_w": 250, "training_load": 100, "aerobic_te": 3.1, "anaerobic_te": 0.5, "vo2max": 45.0,
        "hr_zones_min": [1.0, 20.0, 10.0, 0.0, 0.0], "calories": 500,
    }  # fmt: skip
    assert second["type"] == "strength_training" and second["duration"] == "0:50:00"
    assert not {"km", "pace", "gap", "cadence", "vo2max"} & second.keys()


def test_sleep():
    night = {
        "id": 1, "calendarDate": "2030-01-02", "sleepTimeSeconds": 27000, "napTimeSeconds": 0,
        "sleepStartTimestampGMT": 21 * HOUR, "sleepEndTimestampGMT": 29 * HOUR,
        "sleepStartTimestampLocal": 22 * HOUR, "sleepEndTimestampLocal": 30 * HOUR,
        "deepSleepSeconds": 5400, "lightSleepSeconds": 14400, "remSleepSeconds": 7200, "awakeSleepSeconds": 1800,
        "awakeCount": 2, "avgSleepStress": 15.04, "avgHeartRate": 50.0,
        "sleepScores": {"totalDuration": {"qualifierKey": "GOOD"}, "overall": {"value": 82, "qualifierKey": "GOOD"}},
        "sleepNeed": {"calendarDate": "2030-01-02", "baseline": 480, "actual": 450},
        "nextSleepNeed": {"calendarDate": "2030-01-03", "baseline": 480, "actual": 510},
    }  # fmt: skip
    assert g.sleep_rows([night]) == [{
        "date": "2030-01-02", "bedtime": "22:00", "wake": "06:00", "sleep_h": 7.5, "deep_h": 1.5, "light_h": 4.0,
        "rem_h": 2.0, "awake_h": 0.5, "awakenings": 2, "score": 82, "need_h": 7.5, "avg_hr": 50, "stress": 15.0,
    }]  # fmt: skip


def test_hrv():
    answer = {"hrvSummaries": [{
        "calendarDate": "2030-01-02", "weeklyAvg": 61, "lastNightAvg": 63, "lastNight5MinHigh": 90,
        "baseline": {"lowUpper": 50, "balancedLow": 55, "balancedUpper": 70, "markerValue": 0.5},
        "status": "BALANCED", "feedbackPhrase": "INVENTED", "createTimeStamp": "2030-01-02T06:00:00.0",
    }]}  # fmt: skip
    assert g.hrv_rows(answer) == [{
        "date": "2030-01-02", "last_night_ms": 63, "weekly_avg_ms": 61, "best_5min_ms": 90,
        "balanced_low": 55, "balanced_high": 70, "status": "BALANCED",
    }]  # fmt: skip


def test_body_battery():
    day = {
        "date": "2030-01-02", "charged": 60, "drained": 50, "startTimestampLocal": "2030-01-02T00:00:00.0",
        "bodyBatteryValuesArray": [[1000, 30], [2000, 25], [3000, 85], [4000, 60], [5000, 40], [6000, 35]],
        "bodyBatteryValueDescriptorDTOList": [
            {"bodyBatteryValueDescriptorIndex": 0, "bodyBatteryValueDescriptorKey": "timestamp"},
            {"bodyBatteryValueDescriptorIndex": 1, "bodyBatteryValueDescriptorKey": "bodyBatteryLevel"},
        ],
        "bodyBatteryActivityEvent": [{"eventType": "SLEEP", "bodyBatteryImpact": 60}],
    }  # fmt: skip
    assert g.battery_rows([day]) == [{"date": "2030-01-02", "charged": 60, "drained": 50, "highest": 85, "lowest": 25}]


def test_daily_summary():
    answer = {"data": [{
        "calendarDate": "2030-01-02", "source": "INVENTED", "includesWellnessData": True,
        "movement": {"steps": {"goal": 8000, "value": 9000, "distanceInMeters": 7000.0}, "pushes": {}},
        "heartRate": {"minValue": 48, "maxValue": 150, "restingValue": 52},
        "stress": {"avgLevel": 28, "maxLevel": 90, "restProportion": 0.5},
        "bodyBattery": {"minValue": 25, "maxValue": 85, "chargedValue": 60, "drainedValue": 50, "latestValue": 35},
        "hydration": {}, "jetLag": {},
    }]}  # fmt: skip
    assert g.daily_rows(answer) == [{
        "date": "2030-01-02", "resting_hr": 52, "stress": 28, "battery_high": 85, "battery_low": 25,
        "steps": 9000, "step_goal": 8000,
    }]  # fmt: skip


def test_vo2max_names_its_sport_inside_generic():
    answer = [
        {"generic": {"calendarDate": "2030-01-02", "vo2MaxPreciseValue": 45.24, "vo2MaxValue": 45.0, "sport": "RUNNING", "subSport": "GENERIC"}},
        {"generic": {"calendarDate": "2030-01-03", "vo2MaxPreciseValue": 44.13, "vo2MaxValue": 44.0, "sport": "WALKING", "subSport": "GENERIC"}},
    ]
    running = {"date": "2030-01-02", "sport": "running", "vo2max": 45.2}
    assert g.vo2_rows(answer) == [running]
    assert g.vo2_rows(answer, "all") == [running, {"date": "2030-01-03", "sport": "walking", "vo2max": 44.1}]


def test_weight():
    entry = {"date": 1000, "calendarDate": "2030-01-02", "weight": 70250.0, "timestampGMT": 1000}
    answer = {
        "dailyWeightSummaries": [{
            "summaryDate": "2030-01-02", "numOfWeightEntries": 1, "minWeight": 70250.0, "maxWeight": 70250.0,
            "latestWeight": entry, "allWeightMetrics": [entry],
        }],
        "totalAverage": {"from": 1000, "until": 2000, "weight": 70250.0},
        "nextDateWeight": entry | {"calendarDate": "2030-02-02", "weightDelta": 100.0},
    }  # fmt: skip
    assert g.weight_rows(answer) == [{"date": "2030-01-02", "kg": 70.25}]


def test_no_weigh_in():
    assert g.weight_rows({"dailyWeightSummaries": [], "totalAverage": {"from": 1000, "until": 2000}}) == []


def test_heart_rate_zones_are_kept_whole():
    zones = [{
        "trainingMethod": "HR_MAX", "restingHeartRateUsed": 50, "lactateThresholdHeartRateUsed": 165,
        "zone1Floor": 95, "zone2Floor": 114, "zone3Floor": 133, "zone4Floor": 152, "zone5Floor": 171,
        "maxHeartRateUsed": 190, "restingHrAutoUpdateUsed": True, "sport": "DEFAULT",
    }]  # fmt: skip
    assert g.clean(zones) == zones
