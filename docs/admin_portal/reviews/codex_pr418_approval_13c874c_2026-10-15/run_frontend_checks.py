"""Reproduces the reviewed invocation in an adjacent frontend git archive.
Prepare: git archive 13c874c frontend | tar -x -C <this directory>
Link frontend/node_modules to an existing installation; no install is performed.
Equivalent orchestration was executed by Codex via a Python heredoc.
"""
import os, subprocess, json, pathlib, time, concurrent.futures
root = pathlib.Path(__file__).resolve().parent
env = {k: os.environ[k] for k in ('HOME','PATH','TMPDIR','LANG') if k in os.environ}
env.update(CI='true', REACT_APP_BACKEND_URL='http://127.0.0.1:4318',
           REACT_APP_POSTHOG_KEY='', REACT_APP_SENTRY_DSN='',
           BUILD_PATH=str(root/'build'), GENERATE_SOURCEMAP='false', BROWSER='none')
craco = str(root/'frontend/node_modules/@craco/craco/dist/bin/craco.js')
def run(label, args):
    cmd = ['node', craco, *args]
    start = time.time()
    with (root/(label+'.log')).open('w') as out:
        result = subprocess.run(cmd, cwd=root/'frontend', env=env, stdout=out, stderr=subprocess.STDOUT)
    metadata = dict(command=cmd, exit_code=result.returncode, seconds=round(time.time()-start,2),
                    source='frontend git archive of 13c874c; shared preinstalled node_modules', environment=env)
    (root/(label+'_metadata.json')).write_text(json.dumps(metadata,indent=2)+'\n')
    print(label, result.returncode, flush=True)
    return result.returncode
if __name__ == '__main__':
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda pair: run(*pair), [
            ('frontend_tests',['test','--watchAll=false','--runInBand','--json','--outputFile='+str(root/'jest_results.json')]),
            ('frontend_build',['build'])]))
    raise SystemExit(any(results))
