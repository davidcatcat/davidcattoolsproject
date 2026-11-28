"""#2960: a failed D6 result record keeps the lifecycle tool's coded error."""

import unittest

from llmtool import task_advance
import test_task_advance


class _CodedError(Exception):
    def __init__(self, code, message=None):
        super().__init__(message if message is not None else code)
        self.code = code


class PublishLifecycleCodeTests(unittest.TestCase):
    # Reuse only the publish fixture (real git repo, bare remote, fake gh);
    # inheriting would run every TaskAdvancePublishTests case again.
    _FIXTURE = test_task_advance.TaskAdvancePublishTests
    TASK_ID = _FIXTURE.TASK_ID
    EXECUTOR_TASK = _FIXTURE.EXECUTOR_TASK
    BRANCH = _FIXTURE.BRANCH
    WRITE_PATHS = _FIXTURE.WRITE_PATHS
    setUp = _FIXTURE.setUp
    git = staticmethod(_FIXTURE.git)
    git_runner = staticmethod(_FIXTURE.git_runner)
    gh = _FIXTURE.gh
    change_file = _FIXTURE.change_file
    publish = _FIXTURE.publish

    def refusal_result(self, error):
        self.change_file()

        def fail(**_kwargs):
            raise error

        # publish() passes self.record_result; an instance attribute overrides
        # the fixture's recording implementation for this call.
        self.record_result = fail
        with self.assertRaises(task_advance._PublishRefusal) as caught:
            self.publish()
        refusal = caught.exception
        self.assertEqual(refusal.code, 'PUBLISH_RESULT_RECORD_FAILED')
        return task_advance._publish_refusal_result(None, self.TASK_ID, refusal)

    def test_coded_lifecycle_error_is_reported_as_metadata(self):
        code = 'ENV_BOOTSTRAP_REJECTED:D6_BOOTSTRAP_SOURCE_MISMATCH'
        result = self.refusal_result(_CodedError(
            code, 'the lifecycle tool failed at /tmp/task'))
        self.assertEqual(result['codes'], ['PUBLISH_RESULT_RECORD_FAILED'])
        self.assertEqual(result['lifecycle_code'], code)
        self.assertNotIn('/tmp/task', repr(result))

    def test_uncoded_error_adds_no_lifecycle_code(self):
        result = self.refusal_result(RuntimeError('record failed'))
        self.assertEqual(result['codes'], ['PUBLISH_RESULT_RECORD_FAILED'])
        self.assertNotIn('lifecycle_code', result)

    def test_invalid_error_code_adds_no_lifecycle_code(self):
        for code in (None, 7, 'lower_case', 'OK:sub', 'OK:SUB:EXTRA',
                     'ENV_BOOTSTRAP_REJECTED ', ' ENV_BOOTSTRAP_REJECTED',
                     'A' * 65, 'OK:'):
            with self.subTest(code=code):
                result = self.refusal_result(_CodedError(code))
                self.assertEqual(result['codes'], ['PUBLISH_RESULT_RECORD_FAILED'])
                self.assertNotIn('lifecycle_code', result)


if __name__ == '__main__':
    unittest.main()
