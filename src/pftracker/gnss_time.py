"""Wall-clock tolerance for live GNSS timestamps."""
import time


def latest_gnss_epoch(clock=time.time):
    # Allow for small host-clock corrections without accepting a bad GNSS date.
    return clock() + 300
