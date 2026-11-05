import test from 'node:test';
import assert from 'node:assert/strict';
import {mkdir,mkdtemp,readFile,readlink,rm,symlink,writeFile} from 'node:fs/promises';
import {join} from 'node:path';
import {tmpdir} from 'node:os';
import {prepareEnvironmentSession,environmentFingerprint} from '../src/environment-session.mjs';
import {environmentManifestPath,parseEnvironmentSpec,resolveEnvironment} from '../src/environments.mjs';
import {environmentRuntime,setEnvironmentMode,updateEnvironment} from '../src/environment-manager.mjs';

async function fixture() {
 const root=await mkdtemp(join(tmpdir(),'environment-access-test-'));
 const data=join(root,'environment-data','tools','baseline');
 await Promise.all(['python','venv','browsers'].map(name=>mkdir(join(data,name),{recursive:true})));
 await writeFile(join(data,'venv/tool.txt'),'old');
 await mkdir(join(root,'environments'));
 const environment={version:'v1',name:'tools',image:'fixture',revision:1,status:'ready',digest:'baseline',runtime:{dataPath:'environment-data/tools/baseline',name:'tools',entries:['python','venv','browsers']},spec:parseEnvironmentSpec({version:'v1',name:'tools',baseImage:'codex-cli:local',pip:['jsonschema']})};
 await writeFile(environmentManifestPath('tools',root),JSON.stringify(environment));
 const verify=async()=>({verified:true,python:'3.12.0',packages:[{name:'jsonschema',version:'4.26.0'},{name:'new-package',version:'1.0.0'}],browsers:[],verifiedAt:new Date().toISOString()});
 return {root,data,environment,options:{stateRoot:root,verify},close:()=>rm(root,{recursive:true,force:true})};
}

test('default writable changes are saved and inherited by the next session without changing existing readers',async()=>{
 const f=await fixture();let writer,reader,next;
 try {
  reader=await prepareEnvironmentSession(f.environment,{...f.options,mode:'readonly'});
  writer=await prepareEnvironmentSession(f.environment,f.options);
  assert.equal(writer.mode,'writable');
  assert.notEqual(writer.runtime.path,reader.runtime.path);
  await writeFile(join(writer.runtime.path,'venv/tool.txt'),'new');
  await assert.rejects(prepareEnvironmentSession(f.environment,f.options),{code:'ENVIRONMENT_BUSY'});
  await assert.rejects(updateEnvironment('tools',f.options),{code:'ENVIRONMENT_BUSY'});
  const result=await writer.finish();
  assert.equal(result.saved,true);assert.equal(result.revision,2);
  assert.equal(await readFile(join(reader.runtime.path,'venv/tool.txt'),'utf8'),'old');
  next=await prepareEnvironmentSession(await resolveEnvironment('tools',{stateRoot:f.root}),{...f.options,mode:'readonly'});
  assert.equal(await readFile(join(next.runtime.path,'venv/tool.txt'),'utf8'),'new');
  const saved=await resolveEnvironment('tools',{stateRoot:f.root});
  assert.ok(saved.spec.pip.includes('new-package'));
 }finally{await writer?.close();await reader?.close();await next?.close();await f.close();}
});

test('unchanged sessions and Python bytecode do not create extra revisions',async()=>{
 const f=await fixture();let session;
 try {
  session=await prepareEnvironmentSession(f.environment,f.options);
  await mkdir(join(session.runtime.path,'venv/__pycache__'));
  await writeFile(join(session.runtime.path,'venv/__pycache__/cache.pyc'),'transient');
  assert.equal((await session.finish()).saved,false);
  assert.equal((await resolveEnvironment('tools',{stateRoot:f.root})).revision,1);
 }finally{await session?.close();await f.close();}
});

test('failed saves keep the selected revision and release the writer lease',async()=>{
 const f=await fixture();let session,next;
 try {
  session=await prepareEnvironmentSession(f.environment,{...f.options,verify:async()=>{throw new Error('Invalid browser');}});
  await writeFile(join(session.runtime.path,'venv/tool.txt'),'broken');
  await assert.rejects(session.finish(),{code:'ENVIRONMENT_SAVE_FAILED'});
  assert.equal((await resolveEnvironment('tools',{stateRoot:f.root})).revision,1);
  assert.equal(await readFile(join(session.runtime.path,'venv/tool.txt'),'utf8'),'broken');
  next=await prepareEnvironmentSession(f.environment,f.options);
  await next.close();
 }finally{await session?.close();await next?.close();await f.close();}
});

test('stored readonly policy and per-session writable overrides do not change each other',async()=>{
 const f=await fixture();let readonly,writer;
 try {
  const environment=await setEnvironmentMode('tools','readonly',{stateRoot:f.root});
  readonly=await prepareEnvironmentSession(environment,f.options);
  assert.equal(readonly.mode,'readonly');assert.ok(readonly.mounts.some(value=>value.endsWith('dst=/workspace/runtime,readonly')));
  writer=await prepareEnvironmentSession(environment,{...f.options,mode:'writable'});
  await assert.rejects(setEnvironmentMode('tools','writable',{stateRoot:f.root}),{code:'ENVIRONMENT_BUSY'});
  await writeFile(join(writer.runtime.path,'venv/tool.txt'),'updated');await writer.finish();
  assert.equal((await resolveEnvironment('tools',{stateRoot:f.root})).mode,'readonly');
 }finally{await readonly?.close();await writer?.close();await f.close();}
});

test('content comparison detects same-size edits and image tool mounts reject symlink escapes',async()=>{
 const f=await fixture();let session;
 try {
  const one=await environmentFingerprint(f.data);await writeFile(join(f.data,'venv/tool.txt'),'NEW');
  assert.notEqual(await environmentFingerprint(f.data),one);
  const altered={...f.environment,runtime:{...f.environment.runtime,layout:'image'}};
  const outside=join(f.root,'outside');await mkdir(outside);
  await rm(join(f.data,'venv'),{recursive:true});await symlink(outside,join(f.data,'venv'));
  await assert.rejects(prepareEnvironmentSession(altered,{...f.options,mode:'readonly'}),{code:'ENVIRONMENT_DATA_INVALID'});
 }finally{await session?.close();await f.close();}
});

test('writable image sessions preserve virtualenv symlinks and reuse the local seed without downloading',async()=>{
 const f=await fixture();let first,next;
 try {
  const environment={...f.environment,imageId:'sha256:seed-fixture'};
  delete environment.runtime;
  await writeFile(environmentManifestPath('tools',f.root),JSON.stringify(environment));
  let exports=0;
  const docker=async args=>{
   exports++;
   assert.ok(args.includes('none'));
   const out=args.find(a=>a.startsWith('type=bind,src=') && a.endsWith('dst=/out')).split(',')[1].slice(4);
   await mkdir(join(out,'venv/bin'),{recursive:true});await mkdir(join(out,'browsers'));
   await symlink('/usr/bin/python3',join(out,'venv/bin/python3'));
   await symlink('python3',join(out,'venv/bin/python'));
   await symlink('venv',join(out,'python'));
   return 'true';
  };
  first=await prepareEnvironmentSession(environment,{...f.options,docker});
  assert.equal(await readlink(join(first.runtime.path,'venv/bin/python')),'python3');
  assert.equal(await readlink(join(first.runtime.path,'python')),'venv');
  assert.ok(first.mounts.some(a=>a.endsWith('dst=/opt/isolated-harness/python')));
  assert.equal((await first.finish()).saved,false);
  next=await prepareEnvironmentSession(environment,{...f.options,docker});
  assert.equal(exports,1);
  assert.equal((await next.finish()).saved,false);
 }finally{await first?.close();await next?.close();await f.close();}
});
