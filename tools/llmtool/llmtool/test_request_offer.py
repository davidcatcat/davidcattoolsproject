"""Bind advisory test requests to one Developer host attempt (#4199)."""

from . import test_request_commands, test_request_record


def _commands(read_paths, write_paths):
    return test_request_commands.test_request_commands({
        'developer': {'read_paths': list(read_paths), 'write_paths': list(write_paths)}})


def _place(selection, position):
    place = selection.test_place(position)
    return place if isinstance(place, dict) and place else None


def advertise(selection, read_paths, write_paths):
    """One prompt must be accurate for every command-enabled destination."""
    try:
        commands = selection.view.setting.assignment(selection.route + '-developer').commands
        hosts = selection.names[:len(selection.entries)]
        return (bool(commands) and all(
            name in hosts and _place(selection, hosts.index(name)) is not None
            for name in commands) and bool(_commands(read_paths, write_paths)))
    except Exception:
        return False


def options(selection, position, host, head, read_paths, write_paths, transport,
            practice=False):
    """Omit the keyword entirely for legacy selections and ineligible hosts.

    ``practice`` (#4950, off unless the caller asks) says that this attempt's
    run directory is prepared with a practice repository, so a request reads
    that directory as the end of the run does.
    """
    try:
        place = _place(selection, position)
        if place is None:
            return {}
        commands = _commands(read_paths, write_paths)
        if not commands:
            return {}
    except Exception:
        return {}

    def request_tests(*, directory, timeout):
        # The remote supervisor translates refusals and exceptions to replies.
        from . import remote_run_dir, remote_test, test_request_run
        return test_request_run.run_test_request(
            head_sha=head, run_place=host, directory=directory, write_paths=write_paths,
            test_commands=commands, test_place=place, timeout=timeout,
            limit=remote_test._FAILURE_EXCERPT_LIMIT, dirs=remote_run_dir,
            summarize=test_request_record.summarize_test_request,
            run_transport=transport, test_transport=transport,
            **({'practice': True} if practice is True else {}))

    return {'request_tests': request_tests}


def reported(remote, offered):
    """Only complete, nonempty supervisor reports can become store records."""
    try:
        if offered:
            raw = remote['test_requests']
            if (type(raw) is dict and set(raw) == {'count', 'results'} and
                    type(raw['count']) is int and raw['count'] > 0 and
                    type(raw['results']) is list and raw['count'] == len(raw['results'])):
                return test_request_record.build_test_request_record(raw['results'])
    except Exception:
        pass
    return None


def attach(developer, source):
    """Advisory evidence must never change the outcome of a run."""
    try:
        value = getattr(source, 'test_requests', None)
        if (developer.get('provider_profile') in ('claude', 'opencode') and
                value and test_request_record.validate_test_request_record(value) and
                value['count']):
            developer['test_requests'] = value
    except Exception:
        pass
