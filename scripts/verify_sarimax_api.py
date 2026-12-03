"""Local API acceptance for CHRONOS-003; no browser or external LLM calls.

Starts and stops only its own isolated preview process. Writes a unique local
receipt, forecasts and analysis; raw business data never leave loopback.
"""
from pathlib import Path
import json
import os
import subprocess
import sys
import time
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main():
    import httpx
    from integrations.sarimax_forecast import SarimaxJobs
    out = ROOT / 'outputs' / 'chronos-003' / ('api-acceptance-' + uuid4().hex)
    out.mkdir(parents=True)
    report = {'status': 'running', 'purpose': '真实SARIMAX本机接口闭环，非浏览器或业务验收',
              'rebuild': '../Scripts/python.exe -B scripts/verify_sarimax_api.py',
              'retention': '内部验证证据，清理前核对任务引用。',
              'external_model_calls': False, 'browser_operations': False, 'checks': {}}
    path = out / 'manifest.json'

    def save():
        path.write_text(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False), encoding='utf-8')

    save()
    print(str(path), flush=True)
    env = dict(os.environ, PYTHONIOENCODING='utf-8', HF_HUB_OFFLINE='1', TRANSFORMERS_OFFLINE='1')
    base = 'http://127.0.0.1:8878'
    with (out / 'server.log').open('w', encoding='utf-8') as log:
        server = subprocess.Popen([sys.executable, '-B', 'scripts/preview_forecast_engine.py',
                                   '--port', '8878', '--no-agent-loop'], cwd=ROOT, env=env,
                                  stdout=log, stderr=log,
                                  creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        try:
            with httpx.Client(base_url=base, trust_env=False, timeout=20,
                              headers={'Origin': base}) as client:
                for _ in range(45):
                    if server.poll() is not None:
                        raise RuntimeError('自建服务已结束，见server.log；不接管已有端口。')
                    try:
                        response = client.get('/forecast-engine-view')
                        if response.status_code == 200:
                            break
                    except httpx.TransportError:
                        pass
                    time.sleep(1)
                else:
                    raise RuntimeError('独立预览未就绪。')
                report['checks']['page_http'] = 200
                payload = dict(operation='forecast', province='广东', energy='插电式混合动力', horizon=3)
                started = client.post('/api/forecast-engine/sarimax-jobs', json=payload)
                assert started.status_code == 202, started.status_code
                run_id = started.json()['run_id']
                report['run_id'] = run_id
                save()
                for _ in range(120):
                    response = client.get('/api/forecast-engine/sarimax-jobs', params={'run_id': run_id})
                    response.raise_for_status()
                    job = response.json()
                    if job['status'] in ('completed', 'failed'):
                        break
                    time.sleep(1)
                else:
                    raise RuntimeError('预测等待超时。')
                assert job['status'] == 'completed', job.get('message')
                assert len(job['data']['forecast']) == 3
                report['checks']['real_forecast'] = True
                (out / 'forecast.json').write_text(json.dumps(job, ensure_ascii=False, indent=2), encoding='utf-8')
                response = client.post('/api/forecast-engine/local-insights',
                                       json={'run_id': run_id, 'question': '未来销量趋势和风险是什么？'})
                assert response.status_code == 200, (response.status_code, response.text[:200])
                analysis = response.json()
                assert analysis['run_id'] == run_id and analysis['mode'] == 'local_deterministic'
                assert analysis['facts']
                (out / 'local-analysis.json').write_text(json.dumps(analysis, ensure_ascii=False, indent=2), encoding='utf-8')
                report['checks']['public_local_assistant'] = True
                restored = SarimaxJobs().get(run_id)
                assert restored['data'] == job['data']
                report['checks']['receipt_restored_fresh_store'] = True
                bad = client.post('/api/forecast-engine/local-insights',
                                  json={'run_id': run_id, 'question': '趋势', 'provider': 'external'})
                assert bad.status_code == 400
                blocked = client.post('/api/forecast-engine/local-insights',
                                      headers={'Origin': 'https://external.invalid'},
                                      json={'run_id': run_id, 'question': '趋势'})
                assert blocked.status_code == 403
                report['checks']['unknown_field_and_external_origin_rejected'] = True
                report['source_sha256'] = job['data']['source_sha256']
                report['cutoff'] = job['data']['data_cutoff']
                report['status'] = 'passed'
                save()
                print('API acceptance passed', flush=True)
        except Exception as exc:
            report.update(status='failed', error=f'{type(exc).__name__}: {exc}')
            save()
            raise
        finally:
            server.terminate()
            try:
                server.wait(timeout=10)
            except subprocess.TimeoutExpired:
                server.kill()
                server.wait(timeout=5)
            report['own_preview_stopped'] = server.poll() is not None
            save()


if __name__ == '__main__':
    main()
