"""Local three-method audit. No network; unique receipts, no source mutations."""
import json, os, sys
from pathlib import Path
from datetime import datetime
from uuid import uuid4
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
os.environ['HF_HUB_OFFLINE']='1'
os.environ['TRANSFORMERS_OFFLINE']='1'
from integrations.chronos2_data import read_workbook, ALL_PROVINCES, FOUR_TYPES
from integrations.chronos2_forecast import calculate, model
from integrations.sarimax_forecast import _run_child, compare_backtests
out=ROOT/'outputs'/'chronos-003'/('comparison-'+uuid4().hex)
out.mkdir()
receipt={'purpose':'三方法真实本机开发窗口比较；非独立留出','started_at':datetime.now().astimezone().isoformat(),'rebuild':'../Scripts/python.exe -B scripts/verify_three_forecasts.py','retention':'内部证据，删除前确认引用','scopes':[],'status':'running'}
def save():
 (out/'manifest.json').write_text(json.dumps(receipt,ensure_ascii=False,indent=2,allow_nan=False),encoding='utf-8')
save()
print(str(out),flush=True)
w=read_workbook()
m=model()
for province,energy in [(ALL_PROVINCES,FOUR_TYPES),('广东','插电式混合动力')]:
 args=dict(operation='backtest',province=province,energy=energy,cutoff=None,horizon=12)
 scope={'arguments':args,'models':{}}
 receipt['scopes'].append(scope);save()
 for name,run in [('chronos',lambda:calculate(w,args,m)),('sarimax',lambda:_run_child(args))]:
  try: scope['models'][name]={'status':'completed','operation':'backtest','data':run()}
  except Exception as exc: scope['models'][name]={'status':'failed','error':str(exc)}
  save();print(province,name,scope['models'][name]['status'],flush=True)
 try: scope['comparison']=compare_backtests(scope['models']['chronos'],scope['models']['sarimax'])
 except Exception as exc: scope['comparison_error']=str(exc)
 save()
receipt['status']='completed';save()
