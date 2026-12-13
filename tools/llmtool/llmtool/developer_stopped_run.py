"""Bounded facts from a launched host run stopped at its deadline (#4190)."""

FIELD = 'stopped_run'
_MAX = (1 << 63) - 1
_OUTCOMES = {
    'claude': ('CLAUDE_TIMEOUT', 'BLOCKED'),
    'opencode': ('REMOTE_RUN_TIMEOUT', 'DEVELOPER_OUTCOME_UNKNOWN'),
}


def _count(value):
    return type(value) is int and 0 <= value <= _MAX


def valid_files(value):
    return (type(value) is dict and set(value) == {'changed_files', 'changed_bytes'}
            and _count(value['changed_files']) and _count(value['changed_bytes'])
            and (value['changed_files'] > 0 or value['changed_bytes'] == 0))


def valid(developer):
    facts = developer.get(FIELD)
    place = developer.get('run_place')
    if (type(place) is not dict or place.get('where') != 'HOST'
            or type(developer.get('provider_profile')) is not str
            or _OUTCOMES.get(developer['provider_profile']) !=
            (developer.get('error_code'), developer.get('state'))
            or type(facts) is not dict or set(facts) != {
                'launch_state', 'stop_confirmed', 'event_count', 'last_event_age_ms',
                'changed_files', 'changed_bytes'}):
        return False
    count = facts['event_count']
    age = facts['last_event_age_ms']
    return (facts['launch_state'] == 'LAUNCHED' and facts['stop_confirmed'] is True
            and _count(count) and (_count(age) if count else age is None)
            and valid_files({key: facts[key] for key in ('changed_files', 'changed_bytes')}))
