import time

from sheets import get_rows, get_sheet
from weather import get_weather_conditions
from weather_triggers import detect_active_events, build_weather_alert, get_weather_preferences

# The alerts already sent that are still going on, so each is sent once: their
# key (weather_triggers.detect_active_events) and the time they count as over
# if they aren't seen again. In memory: a restart sends them once more.
sent_alerts = {}

def build_weather_messages():
    """Check weather and return any alert messages to send."""
    try:
        # Zip code, and what the messages can mention (the filter size)
        zip_code = None
        home_info_lines = []
        for row in get_rows("property_profile") or []:
            home_info_lines.append(f"{row['Field']}: {row['Value']}")
            value = str(row["Value"]).strip()
            if value and str(row["Field"]).strip().lower() == "zip code":
                zip_code = value.zfill(5)       # the sheet drops a leading zero

        if not zip_code:
            print("No zip code found in Property_Profile, or the sheet can't be read")
            return []

        home_info_str = "\n".join(home_info_lines)

        # Get weather conditions
        conditions = get_weather_conditions(zip_code)
        if not conditions:
            return []

        # Get tasks and preferences
        tasks = get_rows("task_library") or []
        preferences = get_weather_preferences(get_sheet())

        # Detect active events
        active_events = detect_active_events(conditions)
        print(f"Active weather events: {[e['key'] for e in active_events]}")

        # Forget the ones that are over: if they come back, that's news
        now, going_on = time.time(), {event["key"] for event in active_events}
        if conditions["alerts"] is not None:        # else which ones are over isn't known
            for key in [k for k, over in sent_alerts.items() if k not in going_on and over <= now]:
                del sent_alerts[key]

        messages = []
        for event in active_events:
            if event["key"] in sent_alerts:
                print(f"Skipping duplicate alert: {event['key']}")
            else:
                msg = build_weather_alert(event, tasks, home_info_str, preferences)
                if not msg:
                    continue
                messages.append(msg)
            sent_alerts[event["key"]] = now + event["lasts"] * 3600

        return messages

    except Exception as e:
        print(f"Weather check error: {e}")
        return []
