"""Constants for the Beurer CosyNight integration."""

DOMAIN = "beurer_cosynight"

SECONDS_PER_MINUTE = 60

TIMER_MIN_MINUTES = 1
TIMER_MAX_MINUTES = 720  # The device supports countdown timers of up to 12 hours
TIMER_DEFAULT_MINUTES = 30

TIMETABLE_UNIQUE_ID_PREFIX = "beurer_cosynight_timetable_"

SERVICE_QUICKSTART = "quickstart"
SERVICE_SET_TIMETABLE = "set_timetable"
SERVICE_DELETE_TIMETABLE = "delete_timetable"
SERVICE_SET_ALL_TIMETABLES_ACTIVE = "set_all_timetables_active"
SERVICE_RENAME_DEVICE = "rename_device"
SERVICE_SET_ACTIVE_DEVICE = "set_active_device"
SERVICE_REMOVE_DEVICE = "remove_device"

CONF_SCAN_INTERVAL = "scan_interval"
DEFAULT_SCAN_INTERVAL = 60  # Seconds between status polls while heating
CONF_IDLE_SCAN_INTERVAL = "idle_scan_interval"
DEFAULT_IDLE_SCAN_INTERVAL = 300  # Seconds between status polls while idle
MIN_SCAN_INTERVAL = 30
MAX_SCAN_INTERVAL = 3600

# After a command, poll faster for a while to confirm it took effect.
COMMAND_FAST_INTERVAL = 15  # Seconds, for the first minute after a command
COMMAND_FAST_WINDOW = 60
COMMAND_MEDIUM_INTERVAL = 30  # Seconds, until COMMAND_MEDIUM_WINDOW
COMMAND_MEDIUM_WINDOW = 300
