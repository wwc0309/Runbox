"""评测归因端到端测试：显式离线模型回放，工具与 Docker 执行均为真实运行。"""
import hashlib
import json
import shutil
from pathlib import Path
from runbox.cli.attribution import verify_attribution_outputs
from runbox.sandbox.executor import SandboxExecutor
from tests.harness_support import execute, reply

SCRIPT = r"""from pathlib import Path
import json, csv
from collections import Counter
import matplotlib.pyplot as plt
BROKEN_TOKEN
records = [json.loads(line) for line in Path('/input/eval_run.jsonl').read_text().splitlines() if line.strip()]
total = len(records)
passed = sum(row['passed'] for row in records)
errors = dict(Counter(row['error_type'] for row in records if not row['passed']))
metrics = {'total_cases':total, 'passed_cases':passed, 'pass_rate':passed/total, 'error_counts':errors}
assert total == 8 and passed == 4 and passed/total == 0.5
assert len(errors) == 4 and all(value == 1 for value in errors.values())
output = Path('/output')
(output/'metrics.json').write_text(json.dumps(metrics, sort_keys=True))
with (output/'failure_distribution.csv').open('w', newline='') as stream:
    writer = csv.writer(stream)
    writer.writerow(['error_type','count'])
    writer.writerows(sorted(errors.items()))
plt.bar(list(errors),list(errors.values()))
plt.xticks(rotation=25, ha='right')
plt.tight_layout()
plt.savefig(output/'failure_distribution.png')
plt.close()
report = '# Badcase attribution\n\nTotal cases: '+str(total)+'\nPassed cases: '+str(passed)+'\nPass rate: '+str(passed/total)+'\n\n'
report += '\n'.join(key+': '+str(value) for key,value in sorted(errors.items()))
report += '\n\nSynthetic fixture. Counts describe injected categories; causal fixes require independent audit and regression.\n'
(output/'report.md').write_text(report)
"""

def test_task1_read_error_patch_rerun_csv_png_report(project_root,tmp_path):
    """核验脚本失败、补丁重跑和完整交付。

    Args:
        project_root: 只读夹具所在工程。
        tmp_path: 独立临时目录。
    Returns:
        无。
    Raises:
        AssertionError: 实测与约定不符。
    """
    for name in ('eval_run.jsonl','eval_spec.md'):
        shutil.copyfile(project_root/'fixtures/evalops_v1'/name,tmp_path/name)
    sha=hashlib.sha256(SCRIPT.encode()).hexdigest()
    def query_last(kwargs):
        """从最近的工具回执提取执行身份。

        Args:
            kwargs: 调用选项。
        Returns:
            执行查询请求。
        Raises:
            KeyError: 执行身份缺失。
        """
        last=json.loads(kwargs['messages'][-1]['content'])
        return reply('get_execution',{'run_id':last['data']['run_id']},cid='inspect-run')
    responses=[reply('list_files',{},cid='list'),
               reply('read_file',{'path':'eval_spec.md'},cid='spec'),
               reply('read_file',{'path':'eval_run.jsonl'},cid='data'),
               reply('search_files',{'pattern':'error_type'},cid='search'),
               reply('write_file',{'path':'analysis.py','content':SCRIPT},cid='write'),
               reply('run_python',{'script_path':'analysis.py','input_paths':['eval_run.jsonl','eval_spec.md']},cid='bad-run'),
               query_last,
               reply('read_file',{'path':'analysis.py'},cid='read-script'),
               reply('apply_patch',{'path':'analysis.py','expected_sha256':sha,'old_text':'BROKEN_TOKEN','new_text':'None'},cid='repair'),
               reply('run_python',{'script_path':'analysis.py','input_paths':['eval_run.jsonl','eval_spec.md']},cid='good-run'),
               query_last,
               reply(text='Completed with checked CSV, PNG and Markdown deliverables.')]
    state,client=execute(tmp_path,responses,executor=SandboxExecutor())
    assert state['status']=='completed',state.get('last_error')
    errors=[e for e in state['events'] if e.get('error_code')=='nonzero_exit']
    assert len(errors)==2  # 失败执行本身及 get_execution 查询的失败台账各计一次。
    assert {e['tool'] for e in state['events'] if e['kind']=='tool'}=={'list_files','read_file','search_files','write_file','apply_patch','run_python','get_execution'}
    checked=verify_attribution_outputs(tmp_path)
    assert checked['all_passed'] and len(client.requests)==12
    evidence=tmp_path / "verified-evidence"
    evidence.mkdir(parents=True,exist_ok=True)
    source=tmp_path/checked['output_relative_path']
    for artifact in source.iterdir():
        if artifact.is_file(): shutil.copyfile(artifact,evidence/artifact.name)
    (evidence/'offline-task1-result.json').write_text(json.dumps({'mode':'offline_model_replay_real_docker','verification':checked,
       'events':state['events'],'model_call_count':state['model_call_count'],'paid_api_calls':0},indent=2),encoding='utf-8')
