import json
import os
import subprocess
import shutil
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch
import blackbox
import launcher


class StageInputTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.runs = self.root/'runs'
        self.previous = self.runs/str(uuid.uuid4())
        self.output = self.previous/'output'
        (self.output/'handoff').mkdir(parents=True)
        (self.output/'handoff/baseline.json').write_text('{"synthetic": true}')
        (self.previous/'state').mkdir()
        (self.previous/'state/old-chat.jsonl').write_text('DO NOT IMPORT')
        (self.previous/'events.jsonl').write_text('DO NOT IMPORT LOG')
        self.input = self.root/'drawings'; self.input.mkdir()
        (self.input/'current.pdf').write_text('synthetic drawing')
        self.skill = self.root/'skill'; self.skill.mkdir()
        (self.skill/'SKILL.md').write_text('Synthetic Step2 Skill')
        self.task = self.root/'task.txt'; self.task.write_text('Use supplied Step1 output and current drawings')

    def prepare(self, primary=None, extra=()):
        return blackbox.prepare(primary or self.input,self.task,self.runs,blackbox.CAPABLE_IMAGE,self.skill,extra_inputs=extra)

    def test_explicit_step1_output_with_drawings_is_independent_snapshot(self):
        run,spec=self.prepare(extra=[self.output])
        self.assertNotEqual(run,self.previous)
        self.assertEqual((run/'input/current.pdf').read_text(),'synthetic drawing')
        self.assertTrue((run/'input/_extra_inputs/extra-1/handoff/baseline.json').is_file())
        self.assertFalse(list((run/'input').rglob('old-chat.jsonl')))
        self.assertFalse(list((run/'input').rglob('events.jsonl')))
        self.assertEqual(list((run/'output').iterdir()),[])
        self.assertEqual(list((run/'state').iterdir()),[])
        self.assertEqual([m['mode'] for m in spec['mounts']],['ro','rw'])
        (self.output/'handoff/baseline.json').write_text('changed upstream')
        self.assertEqual((run/'input/_extra_inputs/extra-1/handoff/baseline.json').read_text(),'{"synthetic": true}')
        manifest=json.loads((run/'manifest.json').read_text())
        self.assertEqual(manifest['input'],blackbox.file_manifest(run/'input'))
        index=json.loads((run/'input/_extra_inputs/INDEX.json').read_text())
        self.assertEqual(index[0]['containerPath'],'/input/_extra_inputs/extra-1')

    def test_recorded_output_can_be_primary_or_selected_subdirectory(self):
        run,_=self.prepare(primary=self.output)
        self.assertTrue((run/'input/handoff/baseline.json').exists())
        another,_=self.prepare(primary=self.output/'handoff')
        self.assertTrue((another/'input/baseline.json').exists())
        self.assertFalse(list((run/'input').rglob('old-chat.jsonl')))

    def test_recorded_output_from_other_archive_root_is_allowed_but_state_is_not(self):
        other_runs = self.root/'other-volume'/'隔离 Skill 测试'/'测试记录'
        previous = other_runs/'another-run'
        output = previous/'output'
        output.mkdir(parents=True)
        (previous/'input').mkdir()
        (previous/'state').mkdir()
        (previous/'run-spec.json').write_text('{}')
        (previous/'manifest.json').write_text('{}')
        (output/'report.txt').write_text('prior output')
        run,_=self.prepare(extra=[output])
        self.assertEqual((run/'input/_extra_inputs/extra-1/report.txt').read_text(),'prior output')
        for forbidden in [previous, previous/'state', previous/'input']:
            with self.subTest(forbidden=forbidden), self.assertRaises(ValueError):
                self.prepare(extra=[forbidden])

    def test_curated_step_output_bundle_can_be_explicitly_selected(self):
        curated = self.runs/'示例B-模块3-step1'
        (curated/'phase1-module3').mkdir(parents=True)
        (curated/'当前交付入口.txt').write_text('当前唯一交付入口')
        (curated/'phase1-module3/output-layout.json').write_text(json.dumps({
            'contract':'tower-phase1-output-layout',
            'directories':{'deliveries':'deliveries','handoff':'handoff'},
        }))
        (curated/'phase1-module3/README.txt').write_text('Step output')
        (curated/'phase1-module3/deliveries').mkdir()
        (curated/'phase1-module3/handoff').mkdir()
        (curated/'phase1-module3/handoff.json').write_text('selected Step1 data')
        run,_=self.prepare(extra=[curated])
        copied=run/'input/_extra_inputs/extra-1'
        self.assertTrue((copied/'phase1-module3/handoff.json').is_file())
        self.assertTrue((copied/'当前交付入口.txt').is_file())
        self.assertEqual(list((run/'state').iterdir()),[])

    def test_curated_step_output_without_entry_note_is_allowed(self):
        curated = self.runs/'示例B-模块4-step1'
        module = curated/'phase1-module4'
        module.mkdir(parents=True)
        (module/'output-layout.json').write_text(json.dumps({
            'contract':'tower-phase1-output-layout',
            'directories':{'deliveries':'deliveries','handoff':'handoff'},
        }))
        (module/'README.txt').write_text('Phase1 output root')
        (module/'deliveries').mkdir()
        (module/'handoff').mkdir()
        run,_=self.prepare(extra=[curated])
        self.assertTrue((run/'input/_extra_inputs/extra-1/phase1-module4/output-layout.json').is_file())

    def test_curated_step_output_with_root_layout_and_custom_name_is_allowed(self):
        curated = self.runs/'示例B-模块1-phase1'
        curated.mkdir()
        (curated/'README.txt').write_text('Phase1 output root')
        (curated/'output-layout.json').write_text(json.dumps({
            'contract':'tower-phase1-output-layout',
            'directories':{'deliveries':'deliveries','handoff':'handoff'},
        }))
        (curated/'deliveries').mkdir()
        (curated/'handoff').mkdir()
        (curated/'CURRENT-DELIVERY.json').write_text('{}')
        run,_=self.prepare(extra=[curated])
        copied=run/'input/_extra_inputs/extra-1'
        self.assertTrue((copied/'CURRENT-DELIVERY.json').is_file())
        self.assertTrue((copied/'handoff').is_dir())

    def test_curated_step_output_with_missing_declared_folder_is_rejected(self):
        curated = self.runs/'arbitrary-name'
        curated.mkdir()
        (curated/'README.txt').write_text('not enough on its own')
        (curated/'output-layout.json').write_text(json.dumps({
            'contract':'tower-phase1-output-layout',
            'directories':{'deliveries':'deliveries','handoff':'handoff'},
        }))
        (curated/'deliveries').mkdir()
        with self.assertRaises(ValueError):
            self.prepare(extra=[curated])

    def test_step2_handoff_bundle_can_be_selected_without_parent_history(self):
        handoff = self.runs/'示例B-模块1-phase1'/'handoff'/'batch'/'step1-result'
        (handoff/'sources').mkdir(parents=True)
        (handoff/'upstream-review').mkdir()
        (handoff/'step1-step2-handoff.json').write_text(json.dumps({
            'contract':'tower-stage1-step2-handoff','schema_version':'1.3.0',
        }))
        (handoff/'review-export-audit.json').write_text(json.dumps({
            'contract':'tower-review-export-recovery-audit',
        }))
        run,_=self.prepare(extra=[handoff])
        copied=run/'input/_extra_inputs/extra-1'
        self.assertTrue((copied/'step1-step2-handoff.json').is_file())
        self.assertTrue((copied/'sources').is_dir())

    def test_unmarked_archive_folder_and_records_root_remain_rejected(self):
        ordinary = self.runs/'示例B-模块3-step1'
        ordinary.mkdir()
        (ordinary/'phase1-module3').mkdir()
        for source in [self.runs, ordinary]:
            with self.subTest(source=source), self.assertRaises(ValueError):
                self.prepare(extra=[source])

    def test_curated_step_bundle_with_wrong_contract_is_rejected(self):
        curated = self.runs/'示例B-模块4-step1'
        module = curated/'phase1-module4'
        module.mkdir(parents=True)
        (module/'output-layout.json').write_text('{}')
        (module/'README.txt').write_text('not a recognized handoff')
        with self.assertRaises(ValueError): self.prepare(extra=[curated])

    def test_run_root_and_conversation_state_are_not_allowed_inputs(self):
        for source in [self.runs,self.previous,self.previous/'state']:
            with self.subTest(source=source):
                with self.assertRaises(ValueError):self.prepare(primary=source)
                with self.assertRaises(ValueError):self.prepare(extra=[source])

    def test_extra_links_and_normal_history_directories_rejected(self):
        link=self.root/'linked-output';link.symlink_to(self.output,target_is_directory=True)
        with self.assertRaises(ValueError):self.prepare(extra=[link])
        (self.output/'linked-chat').symlink_to(self.previous/'state',target_is_directory=True)
        with self.assertRaises(ValueError):self.prepare(extra=[self.output])
        with self.assertRaises(ValueError):blackbox.input_source(Path.home()/'.codex',self.runs)

    def test_duplicate_and_reserved_namespace_rejected(self):
        with self.assertRaises(ValueError):self.prepare(extra=[self.input])
        (self.input/'_extra_inputs').mkdir()
        with self.assertRaises(ValueError):self.prepare(extra=[self.output])

    def renamed_record(self):
        renamed = self.runs/'V6.5.3-模块二'
        self.previous.rename(renamed)
        self.previous = renamed
        self.output = renamed/'output'
        (renamed/'run-spec.json').write_text('{}')
        (renamed/'manifest.json').write_text('{}')
        return renamed

    def test_renamed_record_output_is_supported_without_importing_state(self):
        self.renamed_record()
        run,_ = self.prepare(extra=[self.output])
        self.assertTrue((run/'input/_extra_inputs/extra-1/handoff/baseline.json').exists())
        self.assertFalse(list((run/'input').rglob('old-chat.jsonl')))
        with self.assertRaises(ValueError): self.prepare(extra=[self.previous])
        with self.assertRaises(ValueError): self.prepare(extra=[self.previous/'state'])

    def test_named_record_requires_real_markers(self):
        self.renamed_record()
        (self.previous/'manifest.json').unlink()
        with self.assertRaises(ValueError): self.prepare(extra=[self.output])
        (self.previous/'manifest.json').symlink_to(self.task)
        with self.assertRaises(ValueError): self.prepare(extra=[self.output])

    def test_picker_selects_only_output_from_named_record_root(self):
        self.renamed_record()
        with patch('launcher.folder',return_value=str(self.previous)):
            selected=launcher.choose_input_folder('Pick input',self.runs,self.runs)
        self.assertEqual(Path(selected),self.output)
        self.assertNotEqual(Path(selected),self.previous)

    def test_picker_selects_only_output_from_record_on_another_volume(self):
        external = self.root/'external'/'隔离 Skill 测试'/'测试记录'
        external.mkdir(parents=True)
        record = external/'named-run'
        (record/'output').mkdir(parents=True)
        (record/'state').mkdir()
        (record/'run-spec.json').write_text('{}')
        (record/'manifest.json').write_text('{}')
        with patch('launcher.folder',return_value=str(record)):
            selected=launcher.choose_input_folder('Pick input',self.runs,self.runs)
        self.assertEqual(Path(selected),record/'output')

    def test_choose_external_runs_root_adds_blackbox_archive_path(self):
        volume = self.root/'external-volume'
        volume.mkdir()
        result = subprocess.CompletedProcess([], 0, stdout='外接硬盘或其他位置', stderr='')
        with patch('launcher.subprocess.run',return_value=result), \
             patch('launcher.folder',return_value=str(volume)):
            selected = launcher.choose_runs_root()
        self.assertEqual(selected,volume/'隔离 Skill 测试'/'测试记录')
        self.assertTrue(selected.is_dir())

    def test_resume_accepts_selected_uuid_run_folder_as_archive_location(self):
        record = self.runs/'00000000-0000-4000-8000-000000000001'
        record.mkdir(parents=True)
        (record/'run-spec.json').write_text('{}')
        (record/'manifest.json').write_text('{}')
        dialog = subprocess.CompletedProcess([], 0, stdout='外接硬盘或其他位置', stderr='')
        with patch('launcher.subprocess.run',return_value=dialog), patch('launcher.folder',return_value=str(record)):
            selected,selected_run=launcher.choose_runs_root(resume=True)
        self.assertEqual(selected,self.runs)
        self.assertEqual(selected_run,record)

    def test_resume_accepts_selected_test_records_folder_directly(self):
        records = self.root/'隔离 Skill 测试'/'测试记录'
        records.mkdir(parents=True)
        dialog = subprocess.CompletedProcess([], 0, stdout='外接硬盘或其他位置', stderr='')
        with patch('launcher.subprocess.run',return_value=dialog), patch('launcher.folder',return_value=str(records)):
            selected,selected_run=launcher.choose_runs_root(resume=True)
        self.assertEqual(selected,records)
        self.assertIsNone(selected_run)

    def test_resume_directly_uses_run_folder_selected_as_storage_location(self):
        runtime = self.root/'.runtime'
        runtime.mkdir()
        (runtime/'node').write_text('node')
        record = self.previous
        config = {'mode':'resume', 'run':str(record), 'skills':[], 'task':''}
        with patch('launcher.ROOT',self.root), patch('launcher.subprocess.run',return_value=subprocess.CompletedProcess([],0)), patch('launcher.window_config',return_value=config), patch('launcher.folder') as folder_picker, patch('launcher.subprocess.call',return_value=0) as call:
            self.assertEqual(launcher.main(),0)
        folder_picker.assert_not_called()
        command=call.call_args.args[0]
        self.assertIn('--resume-run',command)
        self.assertEqual(command[command.index('--resume-run')+1],str(record))

    def test_picker_invalid_state_can_be_reselected_without_restart(self):
        self.renamed_record()
        from types import SimpleNamespace
        with patch('launcher.folder',side_effect=[str(self.previous/'state'),str(self.output)]), patch('launcher.subprocess.run',return_value=SimpleNamespace(returncode=0,stdout='重新选择\n')) as dialog:
            selected=launcher.choose_input_folder('Pick input',self.runs,self.runs)
        self.assertEqual(Path(selected),self.output)
        self.assertEqual(dialog.call_count,1)
        self.assertIn(str(self.previous/'state'),dialog.call_args.args[0][-1])

    @unittest.skipUnless(os.environ.get('BLACKBOX_TEST_NODE') or shutil.which('node'), 'Node required')
    def test_cross_language_manifest_order_and_content_validation(self):
        # Path component order differs from full-string order even for ASCII;
        # Python and JavaScript also differ for astral versus BMP characters.
        (self.output/'work/run-r001').mkdir(parents=True)
        (self.output/'work/run-r001/.DS_Store').write_text('synthetic metadata')
        (self.output/'work/run-r001.stdout.json').write_text('synthetic data')
        (self.output/'📄.txt').write_text('astral filename')
        (self.output/'\ue000.txt').write_text('BMP filename')
        (self.skill/'scripts/process').mkdir(parents=True)
        (self.skill/'scripts/process/data.json').write_text('synthetic tool data')
        (self.skill/'scripts/process.json').write_text('synthetic tool config')
        run,_=self.prepare(extra=[self.output])
        node=os.environ.get('BLACKBOX_TEST_NODE') or shutil.which('node')
        script="import {validateSnapshots} from './capable-policy.mjs'; import {readFile} from 'node:fs/promises'; const p=process.argv[1]; await validateSnapshots(p,JSON.parse(await readFile(p,'utf8')));"
        def check():
            return subprocess.run([node,'--input-type=module','-e',script,str(run/'run-spec.json')],cwd=blackbox.ROOT,capture_output=True,text=True)
        first=check();self.assertEqual(first.returncode,0,first.stderr)
        manifest_path=run/'manifest.json';original=json.loads(manifest_path.read_text())
        reordered=json.loads(manifest_path.read_text());reordered['input'].reverse();reordered['skills'][0]['files'].reverse()
        manifest_path.write_text(json.dumps(reordered));self.assertEqual(check().returncode,0)
        reordered['input'].append(reordered['input'][0]);manifest_path.write_text(json.dumps(reordered))
        self.assertNotEqual(check().returncode,0,'Duplicate entries must be rejected')
        manifest_path.write_text(json.dumps(original))
        target=run/'input/_extra_inputs/extra-1/work/run-r001.stdout.json';target.write_text('changed content')
        self.assertNotEqual(check().returncode,0,'Changed file contents must be rejected')
        target.write_text('synthetic data');target.unlink()
        self.assertNotEqual(check().returncode,0,'Missing file must be rejected')
        target.write_text('synthetic data');(run/'input/unauthorized.txt').write_text('added content')
        self.assertNotEqual(check().returncode,0,'Added files must be rejected')
        (run/'input/unauthorized.txt').unlink()
        (run/'skills/target/scripts/process.json').write_text('changed tool')
        self.assertNotEqual(check().returncode,0,'Changed Skill contents must be rejected')

    def test_resume_manifest_is_order_independent_but_not_duplicate_tolerant(self):
        run,_=self.prepare(extra=[self.output])
        home=run/'state/runs/interactive/codex-home'
        (home/'sessions').mkdir(parents=True)
        (home/'sessions/session.jsonl').write_text('{}\n')
        manifest_path=run/'manifest.json';manifest=json.loads(manifest_path.read_text())
        manifest['input'].reverse();manifest['skills'][0]['files'].reverse()
        manifest_path.write_text(json.dumps(manifest))
        blackbox.resume_existing(run,self.runs)
        manifest['input'].append(manifest['input'][0]);manifest_path.write_text(json.dumps(manifest))
        with self.assertRaises(ValueError):blackbox.resume_existing(run,self.runs)

    def test_cli_plan_captures_multiple_input_directories(self):
        other=self.root/'catalog';other.mkdir();(other/'profiles.csv').write_text('synthetic catalog')
        self.assertEqual(blackbox.main(['--plan','--input',str(self.input),'--skill',str(self.skill),'--task-file',str(self.task),'--runs',str(self.runs),'--extra-input',str(self.output),'--extra-input',str(other)]),0)
        created=[p for p in self.runs.iterdir() if p!=self.previous][0]
        self.assertTrue((created/'input/_extra_inputs/extra-2/profiles.csv').exists())
        self.assertEqual(len(json.loads((created/'input-sources.json').read_text())),3)

    def test_launcher_passes_extra_data_separately_from_skills(self):
        config = {'mode':'new', 'runs':str(self.runs), 'inputs':[str(self.input),str(self.output)], 'skills':[str(self.skill)], 'task':''}
        with patch('launcher.subprocess.run'), patch('launcher.window_config',return_value=config), patch('launcher.shutil.which',return_value='/test/node'), patch('launcher.subprocess.call',return_value=0) as call:
            self.assertEqual(launcher.main(),0)
        args=call.call_args.args[0]
        self.assertEqual(args[args.index('--extra-input')+1],str(self.output))
        self.assertEqual(args[args.index('--runs')+1],str(self.runs))
        self.assertNotIn('--resume-run',args)
        self.assertNotIn('--helper-skill',args)
