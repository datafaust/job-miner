"""Offline guards for the paid, isolated Solar adapter."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
from experiments.ling_pilot import solar, solar_assessment


class SolarTests(unittest.TestCase):
    def test_invalid_response_is_retained_without_retry(self):
        raw={'provider':'Upstage','choices':[{'finish_reason':'stop','message':{'content':'{broken'}}], 'usage':{'cost':0.01}}
        response=Mock(status_code=200,text=json.dumps(raw))
        response.json.return_value=raw
        with tempfile.TemporaryDirectory() as temp, patch.object(solar.requests,'post',return_value=response) as post, patch.object(solar.resume_models,'openrouter_key',return_value='test'):
            folder=Path(temp)
            with self.assertRaises(json.JSONDecodeError):
                solar.infer(folder,'assessment','instructions\nPOSTING:\nposting',{})
            self.assertEqual(post.call_count,1)
            payload=post.call_args.kwargs['json']
            self.assertEqual(payload['model'],solar.MODEL)
            self.assertFalse(payload['provider']['allow_fallbacks'])
            self.assertTrue(payload['provider']['require_parameters'])
            self.assertEqual(payload['reasoning'],{'enabled':False})
            self.assertEqual(payload['temperature'],0)
            self.assertTrue(payload['response_format']['json_schema']['strict'])
            self.assertIn(solar.CORRECTION,payload['messages'][0]['content'])
            self.assertEqual(json.loads((folder/'assessment.response.json').read_text()),raw)
            self.assertTrue((folder/'assessment.timing.json').exists())

    def test_assessment_correction_reuses_tasks_without_inference(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            folder=root/'jobs/001'
            folder.mkdir(parents=True)
            frozen={'tasks':{'C1':{'task':'portable work','essential':True}},'eligibility':[]}
            (folder/'checklist.json').write_text(json.dumps(frozen))
            with patch.object(solar_assessment,'SOURCE',root), patch.object(solar,'infer') as infer:
                self.assertEqual(solar_assessment.infer(folder,'checklist','unused',{}),frozen)
                infer.assert_not_called()
                solar_assessment.infer(folder,'assessment','instructions\nPOSTING:\ndata',{})
                self.assertIn(solar_assessment.ASSESSMENT_CORRECTION,infer.call_args.args[2])
                self.assertEqual(infer.call_count,1)


if __name__=='__main__':unittest.main()
