import test from 'node:test';
import assert from 'node:assert/strict';
import {EventEmitter} from 'node:events';
import {execFile} from 'node:child_process';
import {promisify} from 'node:util';
import {mkdtemp,mkdir,readFile,readdir,realpath,rm,writeFile} from 'node:fs/promises';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import {fileURLToPath} from 'node:url';
import {listEnvironments,resolveEnvironment,environmentManifestPath,parseEnvironmentSpec,buildEnvironment} from '../src/environments.mjs';
import {environmentRuntime,importEnvironment,removeEnvironment,updateEnvironment} from '../src/environment-manager.mjs';
const exec=promisify(execFile);
const readJson=async p=>JSON.parse(await readFile(p,'utf8'));
const runner=fileURLToPath(new URL('../bin/contained-harness.mjs',import.meta.url));

async function fixture() {
 const root=await mkdtemp(join(tmpdir(),'unified-environment-test-'));
 const stateRoot=join(root,'state'); const source=join(root,'source');
 await Promise.all(['python','venv','browsers'].map(e=>mkdir(join(source,e),{recursive:true})));
 await writeFile(join(source,'venv/installed.txt'),'original');
 let failed=false;
 const commands=[];
 const spawnProcess=(_command,args,options)=>{
  commands.push(args);
  const child=new EventEmitter(); child.stdout=new EventEmitter(); child.stderr=new EventEmitter();
  process.nextTick(async()=>{
   try {
    let output='',code=0;
    if(args[0]==='image' && args[1]==='inspect') output=JSON.stringify({Id:'sha256:fixture',Os:'linux',Architecture:'arm64',Config:{Labels:{'org.openai.codex.version':'0.165.0'}}});
    if(args[0]==='run') {
     const script=args.at(-1);
     if(script.includes('m.distributions()')) output=JSON.stringify({packages:[{name:'jsonschema',version:'4.26.0'}],browsers:['chromium'],python:'3.12.14'});
     else if(script.includes('pip_python=')) {
      assert.ok(args.includes('bridge'));
      const data=args.find(a=>a.startsWith('type=bind,src=') && a.endsWith('dst=/run/managed-runtime')).split(',')[1].slice(4);
      await writeFile(join(data,'venv/installed.txt'),'updated');
     } else if(failed) {code=1;child.stderr.emit('data','Probe failed');}
    }
    if(args[0]==='build') {
     const dockerfile=await readFile(join(options.cwd,'Dockerfile'),'utf8');
     assert.match(dockerfile,/apt-get upgrade/);
     assert.doesNotMatch(dockerfile,/FROM isolated-harness-runtime-source/);
     if(args.includes('--target')) assert.ok(args.includes('--no-cache'));
     else assert.equal(args.includes('--no-cache'),false);
    }
    child.stdout.emit('data',output);child.emit('exit',code);child.emit('close',code);
   } catch(error) {child.emit('error',error);}
  });
  return child;
 };
 return {root,source,stateRoot,commands,options:{stateRoot,spawnProcess,resolveProxy:async()=>({status:'none',environment:{}}),readTrustBundle:async()=>undefined},fail:value=>{failed=value;},close:()=>rm(root,{recursive:true,force:true})};
}

test('legacy imports migrate into one inventory, launch without a separate runtime name and stay removed',async()=>{
 const f=await fixture();
 try {
  const legacy=join(f.stateRoot,'runtimes','legacy');await mkdir(legacy,{recursive:true});
  for(const e of ['python','venv','browsers'])await mkdir(join(legacy,e));
  await writeFile(join(legacy,'runtime.json'),JSON.stringify({version:'v1',name:'legacy',containerPath:'/workspace/runtime',digest:'a'.repeat(64),entries:['python','venv','browsers']}));
  const records=await listEnvironments({stateRoot:f.stateRoot});
  assert.deepEqual(records.map(e=>e.name),['legacy']);
  assert.equal((await environmentRuntime(records[0],f.options)).path,await realpath(legacy));
  assert.equal((await listEnvironments({stateRoot:f.stateRoot})).length,1);
  const listed=await exec(process.execPath,[runner,'environment','list'],{env:{...process.env,ISOLATED_HARNESS_STATE_ROOT:f.stateRoot}});
  assert.match(listed.stdout,/NAME.*REVISION/);assert.match(listed.stdout,/legacy/);
  const json=await exec(process.execPath,[runner,'environment','list','--json'],{env:{...process.env,ISOLATED_HARNESS_STATE_ROOT:f.stateRoot}});
  assert.equal(JSON.parse(json.stdout).environments[0].name,'legacy');
  await removeEnvironment('legacy',f.options);
  assert.deepEqual(await listEnvironments({stateRoot:f.stateRoot}),[]);
  assert.equal((await readJson(join(legacy,'runtime.json'))).name,'legacy');
 }finally{await f.close();}
});

test('an imported environment updates by publishing a new immutable revision and preserves the old data',async()=>{
 const f=await fixture();
 try {
  const old=await importEnvironment({name:'tools',source:f.source,...f.options});
  const oldData=(await environmentRuntime(old,f.options)).path;
  await mkdir(join(oldData,'npm/lib/node_modules/example'),{recursive:true});
  await writeFile(join(oldData,'npm/lib/node_modules/example/package.json'),JSON.stringify({name:'example',version:'1.0.0'}));
  const updated=await updateEnvironment('tools',f.options);
  const newData=(await environmentRuntime(updated,f.options)).path;
  assert.equal(updated.revision,2);assert.notEqual(oldData,newData);
  assert.equal(await readFile(join(oldData,'venv/installed.txt'),'utf8'),'original');
  assert.equal(await readFile(join(newData,'venv/installed.txt'),'utf8'),'updated');
  assert.equal((await readJson(join(newData,'npm/lib/node_modules/example/package.json'))).name,'example');
  assert.equal((await resolveEnvironment('tools',f.options)).runtime.dataPath,updated.runtime.dataPath);
  f.fail(true);
  await assert.rejects(updateEnvironment('tools',f.options),/Probe failed/);
  assert.equal((await resolveEnvironment('tools',f.options)).runtime.dataPath,updated.runtime.dataPath);
  const paths=await readdir(join(f.stateRoot,'environment-data','tools'));
  assert.equal(paths.filter(p=>p!=='runtimes').length,1);
 }finally{await f.close();}
});

test('replacing a bundle under the same environment name is verified and increments its revision',async()=>{
 const f=await fixture();
 try {
  const old=await importEnvironment({name:'tools',source:f.source,...f.options});
  const updated=await updateEnvironment('tools',{...f.options,source:f.source});
  assert.equal(updated.revision,2);assert.notEqual(updated.runtime.dataPath,old.runtime.dataPath);
  await assert.rejects(importEnvironment({name:'tools',source:f.source,...f.options}),{code:'ENVIRONMENT_EXISTS'});
 }finally{await f.close();}
});

test('a prepared environment refresh bypasses old snapshots but ordinary prebuild reuses the refreshed revision',async()=>{
 const f=await fixture();
 try {
  await mkdir(join(f.stateRoot,'environments'),{recursive:true});
  const spec=parseEnvironmentSpec({version:'v1',name:'analysis',baseImage:'codex-cli:local',pip:['jsonschema']});
  const old={version:'v1',name:'analysis',image:'old:ready',digest:'old',revision:1,trust:'none',spec};
  await writeFile(environmentManifestPath('analysis',f.stateRoot),JSON.stringify(old));
  f.fail(true);
  await assert.rejects(updateEnvironment('analysis',f.options));
  assert.equal((await readJson(environmentManifestPath('analysis',f.stateRoot))).image,'old:ready');
  f.fail(false);
  const updated=await updateEnvironment('analysis',{...f.options,pull:true});
  assert.equal(updated.revision,2);assert.equal(updated.refreshed,true);assert.equal(updated.runtimeReused,false);
  assert.ok(f.commands.some(c=>c[0]==='pull' && c[1]==='node:22-bookworm-slim'));
  const path=join(f.root,'spec.json');await writeFile(path,JSON.stringify(spec));
  const reused=await buildEnvironment(path,f.options);
  assert.equal(reused.reused,true);assert.equal(reused.revision,2);
 }finally{await f.close();}
});

test('removal protects bases referenced by an imported environment and failed imports never register',async()=>{
 const f=await fixture();
 try {
  await mkdir(join(f.stateRoot,'environments'),{recursive:true});
  const base={version:'v1',name:'base',image:'fixture:base',digest:'base',spec:parseEnvironmentSpec({version:'v1',name:'base',baseImage:'codex-cli:local',pip:['jsonschema']})};
  await writeFile(environmentManifestPath('base',f.stateRoot),JSON.stringify(base));
  f.fail(true);
  await assert.rejects(importEnvironment({name:'broken',source:f.source,baseEnvironment:'base',...f.options}),/Probe failed/);
  assert.deepEqual((await listEnvironments(f.options)).map(e=>e.name),['base']);
  f.fail(false);
  await importEnvironment({name:'tools',source:f.source,baseEnvironment:'base',...f.options});
  await assert.rejects(removeEnvironment('base',f.options),{code:'ENVIRONMENT_IN_USE'});
  await removeEnvironment('tools',f.options);
  await removeEnvironment('base',f.options);
  assert.deepEqual(await listEnvironments(f.options),[]);
 }finally{await f.close();}
});

test('refreshing a writable image snapshot replaces old image identities so storage collection can retire them',async()=>{
 const f=await fixture();
 try{
  const old=await importEnvironment({name:'tools',source:f.source,...f.options});
  old.runtime.layout='image';old.imageId='sha256:old-execution';old.runtimeImageId='sha256:old-dependencies';
  old.runtimeImage='old-dependencies:ready';
  old.baseSpec=parseEnvironmentSpec({version:'v1',name:'tools',baseImage:'codex-cli:local',pip:['jsonschema']});
  await writeFile(environmentManifestPath('tools',f.stateRoot),JSON.stringify(old));
  const updated=await updateEnvironment('tools',f.options);
  assert.equal(updated.imageId,'sha256:fixture');
  assert.equal(updated.runtimeImageId,'sha256:fixture');
  assert.notEqual(updated.runtimeImage,old.runtimeImage);
  assert.equal(updated.previous.imageId,'sha256:old-execution');
 }finally{await f.close();}
});
