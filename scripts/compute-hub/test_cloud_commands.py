import contextlib
import io
import json
import unittest
from unittest.mock import patch

from cloud_router import main
from compute_hub import Denied


class CloudCommandTests(unittest.TestCase):
    def invoke(self, result=None, error=None):
        output=io.StringIO()
        with patch("cloud_router.dispatch_command", return_value=result, side_effect=error), contextlib.redirect_stdout(output):
            status=main(["submit", "--job-id", "a"*64, "--runtime", "CPU", "--recipe", "recipe-"+"b"*64])
        return status,json.loads(output.getvalue())

    def test_submit_requires_verified_result_and_cleanup(self):
        for result in ({"result_verified":False,"cleanup_verified":True},
                       {"result_verified":True,"cleanup_verified":False},
                       {"state":"unknown"}):
            status,actual=self.invoke(result)
            self.assertEqual(status,2)
            self.assertEqual(actual,result)
        self.assertEqual(self.invoke({"result_verified":True,"cleanup_verified":True})[0],0)

    def test_denied_submit_is_an_explicit_nonzero_blocker(self):
        status,result=self.invoke(error=Denied("owner policy unavailable"))
        self.assertEqual(status,2)
        self.assertEqual(result,{"state":"blocked","reason":"owner policy unavailable"})


if __name__=="__main__":unittest.main()
