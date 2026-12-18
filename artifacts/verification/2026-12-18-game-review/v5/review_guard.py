"""Quiescence and recovery policy for the reviewed Web release."""
from contextlib import ExitStack, contextmanager
import fcntl
from pathlib import Path

from release_common import drain, pid, require, service, show


@contextmanager
def locks():
    with ExitStack() as handles:
        for path in ('chickenbro-release.lock', 'chickenbro-simc-runtime-update.lock'):
            handle = handles.enter_context((Path('/run/lock') / path).open('a'))
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def unit_state(unit, *, recovering, allow_retry=False):
    state = show(unit, 'ActiveState')
    main, control = int(show(unit, 'MainPID')), int(show(unit, 'ControlPID'))
    if state == 'active' and main > 1 and control == 0:
        require(main == pid(unit), 'changing service ' + unit)
        return 'active'
    if (recovering and allow_retry and state == 'activating' and main == control == 0
            and show(unit, 'SubState') == 'auto-restart'):
        return 'retry'
    require(recovering and state in ('failed', 'inactive') and main == control == 0,
            'unexpected service state ' + unit)
    return 'offline'


def service_present(unit, *, recovering, allow_retry=False):
    return unit_state(unit, recovering=recovering, allow_retry=allow_retry) == 'active'


def stopped(pairs, idle):
    return (all(not service_present(unit, recovering=True) for pair in pairs.values() for unit in pair)
            and all(idle(db) for db in pairs))


def pause(pairs, idle, *, before_start=lambda: None):
    # Disable ingress before stopping consumers. Restore previously running
    # services if the initial drain is interrupted, never change a live pointer.
    active = [u for pair in pairs.values() for u in pair
              if unit_state(u, recovering=True, allow_retry=True) != 'offline']

    def resume():
        if active:
            before_start()
            service('start', *active)

    for db in pairs:
        drain(db, idle)
    try:
        for db, pair in pairs.items():
            service('stop', pair[0])
            drain(db, idle)
            service('stop', *pair[1:])
        require(stopped(pairs, idle), 'queue changed before switch')
    except BaseException:
        resume()
        raise
    return resume


def fence(stop, safe):
    resume = stop()
    try:
        require(safe(), 'cannot switch with live consumers or outstanding jobs')
    except BaseException:
        if resume:
            resume()
        raise


def transition(stop, safe, change, restore):
    fence(stop, safe)
    try:
        change()
    except BaseException as failure:
        try:
            stop()
        except BaseException:
            # The state check below is authoritative for an already crashed unit.
            pass
        if not safe():
            raise RuntimeError('cannot recover while services or work remain active') from failure
        restore()
        raise
