"""SARIMAX outbound regression: synthetic data, intercepted transport only."""
import copy
import unittest
from unittest.mock import patch
from test_forecast_deepseek import fixture, Response, SENTINEL
from integrations import forecast_deepseek as m
from integrations.sarimax_forecast import MODEL_NAME
from integrations import forecast_local_assistant as local
from test_forecast_insights import fixture as insight_fixture
class SarimaxPrivacy(unittest.TestCase):
 def test_local_public_entry_accepts_sarimax_without_network(self):
  workbook,data,history=insight_fixture()
  run_id='sarimax-'+'b'*32
  context={'result':data,'history':history,'workbook':workbook,'run_id':run_id}
  with patch.object(local,'load_result',return_value=context) as load,patch('socket.create_connection',side_effect=AssertionError('network forbidden')):
   result=local.answer({'run_id':run_id,'question':'未来销量是什么趋势？'})
  load.assert_called_once_with(run_id,None)
  self.assertEqual(result['mode'],'local_deterministic')
  self.assertEqual(result['run_id'],run_id)
  self.assertTrue(result['facts'])
 def test_related_job_requires_same_model_and_valid_id(self):
  run_id='sarimax-'+'b'*32
  accepted=local.validate_request({'run_id':run_id,'related_run_id':'sarimax-'+'c'*32,'question':'回测误差'})
  self.assertEqual(accepted['run_id'],run_id)
  for related in ['chronos-'+'c'*32,'sarimax-invalid']:
   with self.assertRaises(ValueError):local.validate_request({'run_id':run_id,'related_run_id':related,'question':'回测误差'})
 def job(self):
  j=fixture();j['run_id']='sarimax-'+'b'*32;j['data'].update(model=MODEL_NAME,scenario='基准（无外部变量）')
  for r in j['data']['forecast']:r['lower_clipped']=False
  return j
 def test_wire_is_future_only(self):
  j=self.job();sent=[]
  self.assertEqual(m.build_forecast_projection(j,j['data'])['scenario'],'基准（无外部变量）')
  class Client:
   def __init__(self,**kw):pass
   def __enter__(self):return self
   def __exit__(self,*a):pass
   def post(self,*a,**kw):sent.append(kw['json']);return Response()
  with patch.object(m.httpx,'Client',Client),patch.object(m,'dotenv_values',return_value={'DASHSCOPE_API_KEY':'synthetic'}):
   m._send_validated(j,j['data'],'risk','flash')
  wire=str(sent);self.assertNotIn(SENTINEL,wire);self.assertNotIn('lower_clipped',wire);self.assertNotIn('backtest',wire)
 def test_history_unknown_scenario_and_backtest_fail_closed(self):
  for mutate in [lambda j:j.update(operation='backtest'),lambda j:j['data'].update(scenario='油价假设'),lambda j:j['data']['forecast'][0].update(actual=SENTINEL),lambda j:j['data'].update(model='unknown')]:
   j=self.job();mutate(j)
   with patch.object(m.httpx,'Client') as client:
    with self.assertRaises(ValueError):m._send_validated(j,j['data'],'risk','flash')
    client.assert_not_called()
if __name__=='__main__':unittest.main()
