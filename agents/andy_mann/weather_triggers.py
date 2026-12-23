# ─── Event → System Mapping ───────────────────────────────────────────────────
# Maps weather events to home systems they affect. A task's own "Weather
# Triggers" cell in the sheet adds it to more events.

EVENT_SYSTEM_MAP = {
    "fire": ["HVAC", "Interior", "Exterior", "Roof"],
    "high_aqi": ["HVAC", "Interior"],
    "winds": ["Roof", "Exterior", "Interior"],
    "santa_ana": ["Roof", "Exterior", "HVAC", "Interior"],
    "rain": ["Exterior", "Roof", "Plumbing"],
    "heat": ["HVAC", "Plumbing"],
    "cold": ["Plumbing", "HVAC", "Exterior"],
    "hail": ["Roof", "Exterior"],
    "earthquake": ["Plumbing", "Roof", "Exterior", "HVAC"],
}

# ─── Event → Phase Thresholds ─────────────────────────────────────────────────
# Phase 1: get ready. Phase 2: it's happening. The *_triggers are the National
# Weather Service's alert names, word for word. It renamed its cold alerts in
# October 2024 and its heat alerts in March 2025 ("Extreme …"); the old names
# stay in the lists.

PHASE_THRESHOLDS = {
    "fire": {
        "phase1_triggers": ["Red Flag Warning", "Fire Warning", "Fire Weather Watch"],
        "phase2_aqi": 150
    },
    "high_aqi": {
        "phase1_aqi": 100,
        "phase2_aqi": 150
    },
    "winds": {
        "phase1_triggers": ["Wind Advisory", "High Wind Watch"],
        "phase2_triggers": ["High Wind Warning"]
    },
    "santa_ana": {
        "phase1_triggers": ["Red Flag Warning"],
        "phase2_triggers": ["High Wind Warning"]
    },
    "rain": {
        "phase1_triggers": ["Flood Watch", "Flash Flood Watch"],
        "phase2_triggers": ["Flood Warning", "Flash Flood Warning"]
    },
    "heat": {
        "phase1_triggers": ["Heat Advisory", "Extreme Heat Watch", "Excessive Heat Watch"],
        "phase2_triggers": ["Extreme Heat Warning", "Excessive Heat Warning"],
        "above": 90     # °F at some point in the hours ahead, when there is no alert
    },
    "cold": {
        "phase1_triggers": ["Freeze Watch", "Cold Weather Advisory", "Extreme Cold Watch", "Wind Chill Advisory"],
        "phase2_triggers": ["Freeze Warning", "Extreme Cold Warning", "Wind Chill Warning"],
        "below": 32
    },
    "hail": {
        "phase1_triggers": ["Severe Thunderstorm Watch"],
        "phase2_triggers": ["Severe Thunderstorm Warning"]
    },
    "earthquake": {
        "phase2_magnitude": 4.0
    }
}

# ─── Phase Detection ──────────────────────────────────────────────────────────

def detect_active_events(conditions):
    """
    Given weather conditions, return a list of active events with their phase:
    {"types": {"fire": 1, "santa_ana": 1}, "phase": 1, "detail": "Red Flag Warning", "key": "..."}
    types: one alert can be about several things, each with its phase, its
    tasks and its switch in the sheet. It's still one event.
    key stays the same from one check to the next while it's the same event;
    detail can hold a live reading (AQI 120 this morning, 131 tonight).
    lasts: it's only over after this many hours without it.
    """
    active, by_alert = [], {}
    limits = PHASE_THRESHOLDS

    def add(event_type, phase, detail, which="", from_alert=None, **more):
        if from_alert in by_alert:
            by_alert[from_alert]["types"][event_type] = phase
            return
        active.append({"types": {event_type: phase}, "phase": phase, "detail": detail,
                       "key": f"{event_type}_phase{phase}_{which}", "lasts": 0, **more})
        if from_alert:
            by_alert[from_alert] = active[-1]

    def alert(event_type, phase):
        """The name of a current weather-service alert for this phase, or None."""
        names = limits[event_type][f"phase{phase}_triggers"]
        return next((a["event"] for a in conditions.get("alerts") or [] if a.get("event") in names), None)

    # Fire, or bad air without a fire warning
    air = conditions.get("air_quality") or {}
    aqi = air.get("aqi") or 0
    fire = alert("fire", 1)
    if fire and aqi >= limits["fire"]["phase2_aqi"]:
        add("fire", 2, f"Active fire conditions + AQI {aqi}", from_alert=fire)
    elif fire:
        add("fire", 1, fire, fire, from_alert=fire)
    elif aqi >= limits["high_aqi"]["phase1_aqi"]:
        phase = 2 if aqi >= limits["high_aqi"]["phase2_aqi"] else 1
        add("high_aqi", phase, f"AQI {aqi} - {air.get('category', '')}")

    for event_type in ("winds", "santa_ana", "rain", "heat", "cold", "hail"):
        phase = 2 if alert(event_type, 2) else 1
        name = alert(event_type, phase)
        if name:
            add(event_type, phase, name, name, from_alert=name)

    # Very hot or freezing in the hours ahead, with no alert out for it. Hot days
    # have cool nights: it's one spell until a whole day stays within the limits
    hours = conditions.get("forecast") or []
    if hours:
        types = {t for e in active for t in e["types"]}
        above, below = limits["heat"]["above"], limits["cold"]["below"]
        (high, high_at), (low, low_at) = max(hours, key=lambda h: h[0]), min(hours, key=lambda h: h[0])
        if high > above and "heat" not in types:
            add("heat", 2 if hours[0][0] > above else 1, f"Up to {high}°F around {high_at}",
                key="hot spell", lasts=36)
        if low < below and "cold" not in types:
            add("cold", 2 if hours[0][0] < below else 1, f"Down to {low}°F around {low_at} - freezing",
                key="freezing spell", lasts=36)

    for quake in conditions.get("earthquakes", []):
        if quake["magnitude"] >= limits["earthquake"]["phase2_magnitude"]:
            add("earthquake", 2, f"M{quake['magnitude']} - {quake['place']} at {quake['time']}", quake.get("id"))

    return active

# ─── Task Matching ────────────────────────────────────────────────────────────

def get_affected_tasks(event_types, tasks):
    """The tasks that one of these events affects: it's in the task's Weather
    Triggers cell, or the task's system is one it's mapped to."""
    systems = {system for t in event_types for system in EVENT_SYSTEM_MAP[t]}
    return [task for task in tasks
            if task.get("System", "") in systems
            or {t.strip().lower() for t in str(task.get("Weather Triggers", "")).split(",")} & set(event_types)]

# ─── Alert Message Builder ────────────────────────────────────────────────────

def build_weather_alert(event, tasks, home_info_str, preferences):
    """Build a personalized alert message for a weather event, or None if all
    it's about is switched off in the sheet's Weather_Preferences tab."""
    phase = event["phase"]
    detail = event["detail"]
    disabled = [d.strip() for d in str(preferences.get("disabled_triggers", "")).split(",")]
    switches = {t: f"{t}_phase{p}" for t, p in event["types"].items() if t not in disabled}
    switches = {t: key for t, key in switches.items()
                if str(preferences.get(key, "true")).strip().lower() != "false"}
    if not switches:
        return None
    affected_tasks = get_affected_tasks(switches, tasks)

    # Get HVAC filter size from home info if relevant
    filter_size = ""
    for line in home_info_str.split("\n"):
        if "filter" in line.lower():
            filter_size = line.split(":", 1)[-1].strip()
            break

    # Build emoji and header
    emoji_map = {
        "fire": "🔥", "high_aqi": "😷", "winds": "💨",
        "santa_ana": "🌬️", "rain": "🌧️", "heat": "🌡️",
        "cold": "🥶", "hail": "⛈️", "earthquake": "🏚️",
    }
    phase_label = {1: "⚠️ HEADS UP", 2: "🚨 ACTIVE ALERT"}
    emoji = emoji_map[next(iter(switches))]

    msg = f"{emoji} {phase_label.get(phase, 'ALERT')}: {detail}\n\n"

    if affected_tasks:
        msg += "Recommended actions to prepare:\n" if phase == 1 else "Recommended actions now:\n"

        for task in affected_tasks[:4]:  # Max 4 tasks per alert
            msg += f"• {task['Task']}"
            if filter_size and "filter" in task["Task"].lower():
                msg += f" (filter size: {filter_size})"
            msg += "\n"

    rows = " and ".join(f"`{key}` = `false`" for key in switches.values())
    msg += f"\nTo stop these, add {rows} to the sheet's `Weather_Preferences` tab."
    return msg

# ─── Preferences Reader ───────────────────────────────────────────────────────

def get_weather_preferences(sheet_obj):
    """Read the (optional) Weather_Preferences tab."""
    try:
        sheet = sheet_obj.worksheet("Weather_Preferences")
        rows = sheet.get_all_records()
        return {str(r["Field"]).strip(): r["Value"] for r in rows}
    except Exception:
        return {}
