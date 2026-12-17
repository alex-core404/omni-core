import base64
import json as jsonlib
import os
import tempfile
import unittest
from io import BytesIO
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import httpx
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image

with patch.dict(os.environ, {"DATABASE_URL": "sqlite://", "ACCESS_TOKEN_EXPIRE_MINUTES": "60"}):
    from app.routers import studio


class TestStudio(unittest.TestCase):
    def setUp(self):
        keys = patch.dict(os.environ, OMNI_DATA_KEY="A" * 43 + "=")
        keys.start()
        self.addCleanup(keys.stop)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.email = 'first@example.org'
        app = FastAPI()
        app.include_router(studio.router)
        app.dependency_overrides[studio.get_current_user] = lambda: self.email
        self.client = TestClient(app)
        self.addCleanup(self.client.close)
        buf = BytesIO()
        Image.new('RGB', (32, 24)).save(buf, 'PNG')
        self.image = buf.getvalue()
        self.calls = []
        self.status = 200

        def send(client, url, json, headers):
            self.calls.append(json)
            return httpx.Response(self.status, request=httpx.Request('POST', url), json={
                'data': [{'b64_json': base64.b64encode(self.image).decode()}], 'usage': {'cost': 1.61}})

        for p in (patch.object(studio, 'DB', Path(temp.name)/'gallery.db'),
                  patch.dict(os.environ, ROUTERAI_API_KEY='mock', STUDIO_USER_DAILY='2', STUDIO_TOTAL_DAILY='3'),
                  patch.object(httpx.Client, 'post', send)):
            p.start()
            self.addCleanup(p.stop)

    def create(self, files=None, **options):
        body = {'request_id': str(uuid4()), 'prompt': 'портрет', **options}
        return self.client.request('POST', '/studio/works', data=body, files=files)

    def gallery(self):
        return self.client.get('/studio/works').json()

    def test_sunburst_auto_and_legacy_client(self):
        first = self.create(generator='mai-flash').json()['id']
        self.assertEqual(self.calls[-1]['aspect_ratio'], '1:1')
        self.assertEqual(self.create(parent=first).status_code, 202)
        self.assertEqual(self.calls[-1]['aspect_ratio'], 'auto')
        for call in self.calls:
            self.assertEqual(call['model'], studio.SUNBURST_MODEL)
            self.assertEqual(call['quality'], 'low')

    def test_edit_and_private_gallery(self):
        first = self.create(files={'files': ('test.png', self.image)}, quality='low').json()['id']
        url = '/studio/works/'+first
        self.assertNotIn('size', self.calls[0])
        self.assertEqual(self.calls[0]['quality'], 'low')
        self.assertEqual(self.calls[0]['aspect_ratio'], 'auto')
        self.assertEqual(self.client.get(url+'/source').headers['content-type'], 'image/jpeg')
        self.assertEqual(self.client.get(url+'/thumb').status_code, 200)
        self.assertEqual(self.client.get(url+'/image').content, self.image)
        self.assertTrue(self.client.patch(url, json={'favorite': True}).is_success)
        self.assertTrue(self.gallery()['works'][0]['favorite'])
        self.assertEqual(self.create(parent=first, quality="medium").status_code, 202)
        self.assertEqual(self.calls[-1]['quality'], 'medium')
        self.assertEqual(self.calls[-1]['resolution'], '1K')
        self.assertEqual(self.calls[-1]['input_references'][0]['image_url']['url'],
                         'data:image/png;base64,'+base64.b64encode(self.image).decode())
        self.assertEqual(self.gallery()['works'][0]['parent'], first)
        self.email = 'second@example.org'
        self.assertFalse(self.gallery()['works'])
        for kind in ('image', 'source', 'thumb'):
            self.assertEqual(self.client.get(url+'/'+kind).status_code, 404)
        self.assertEqual(self.client.patch(url, json={'favorite': False}).status_code, 404)
        self.assertEqual(self.create(parent=first).status_code, 404)
        self.assertEqual(len(self.calls), 2)

    def test_personal_image_limit(self):
        with patch.dict(os.environ, STUDIO_TOTAL_DAILY='12'), patch.dict(
                studio.STUDIO_IMAGE_LIMITS, {studio.owner_id(self.email): 10}):
            for remaining in range(10, 0, -1):
                self.assertEqual(self.gallery()['remaining'], remaining)
                self.assertEqual(self.create().status_code, 202)
            self.assertEqual(self.gallery()['remaining'], 0)
            self.assertEqual(self.create().status_code, 429)
            self.email = 'second@example.org'
            self.assertEqual(self.gallery()['remaining'], 2)
            self.assertEqual(len(self.calls), 10)

    def test_quota_and_replay(self):
        first = self.create().json()['id']
        self.assertEqual(self.calls[0]['aspect_ratio'], '1:1')
        self.assertNotIn('input_references', self.calls[0])
        self.assertEqual(self.create(request_id=first).status_code, 202)
        self.assertEqual(self.gallery()['remaining'], 1)
        self.assertEqual(self.create().status_code, 202)
        self.assertEqual(self.create().status_code, 429)
        self.email = 'second@example.org'
        self.assertEqual(self.create().status_code, 202)
        self.assertEqual(self.create().status_code, 429)
        self.assertEqual(len(self.calls), 3)

    def test_invalid_and_provider_failure(self):
        self.assertEqual(self.create(files={'files': ('test.png', b'invalid')}).status_code, 422)
        self.assertEqual(self.create(quality='other').status_code, 422)
        self.assertEqual(self.create(prompt=' ').status_code, 422)
        self.assertFalse(self.calls)
        self.status = 429
        self.create()
        work = self.gallery()['works'][0]
        self.assertEqual(work['state'], 'failed')
        self.assertNotIn('cost', work)
        self.assertEqual(len(self.calls), 1)

    def turn(self, thread, prompt, request_id=None, **options):
        return self.client.request('POST','/studio/turns',data={
            'thread': thread, 'request_id': request_id or str(uuid4()), 'prompt': prompt, **options})

    def test_slow_image_and_late_result(self):
        thread = str(uuid4())
        with patch.object(studio, 'generate') as job, patch.object(
                studio,'studio_plan',return_value=('image','Портрет')):
            work = self.turn(thread,'Рисуй').json()['result']
        start = self.gallery()['works'][0]['created']
        for seconds in (389,599):
            with patch.object(studio.time,'time',return_value=start+seconds):
                self.assertEqual(self.gallery()['works'][0]['state'],'pending')
                self.assertEqual(self.gallery()['remaining'],1)
                self.assertEqual(self.turn(thread,'',reuse=work,retry=True).status_code,409)
        with patch.object(studio.time,'time',return_value=start+601):
            item = self.gallery()['works'][0]
            self.assertTrue(item['delayed'])
            self.assertEqual(item['state'],'failed')
            self.assertEqual(self.gallery()['remaining'],2)
        studio.generate(*job.call_args.args)
        self.assertEqual(self.gallery()['works'][0]['state'],'ready')
        self.assertEqual(self.client.get('/studio/works/'+work+'/image').content,self.image)
        self.assertEqual(self.turn(thread,'',reuse=work,retry=True).status_code,409)
        self.assertEqual(len(self.calls),1)

    def test_provider_payment_failure_keeps_personal_quota(self):
        self.status = 402
        before = self.gallery()['remaining']
        self.create()
        gallery = self.gallery()
        self.assertEqual(gallery['remaining'], before)
        work = gallery['works'][0]
        self.assertEqual(work['state'], 'failed')
        self.assertIn('временно недоступно', work['error'])
        self.assertNotIn('оплат', work['error'])
        self.assertEqual(len(self.calls), 1)

    def test_discuss_then_create_separate_threads(self):
        a,b = str(uuid4()),str(uuid4())
        with patch.object(studio,'studio_plan',side_effect=[
                ('chat','1. Море 2. Горы'), ('chat','Привет'), ('image','Портрет на фоне гор')]) as plan:
            self.assertIsNone(self.turn(a,'Предложи идеи').json()['result'])
            self.assertIsNone(self.turn(b,'Привет').json()['result'])
            self.assertEqual(self.gallery()['remaining'],2)
            self.assertEqual(plan.call_args.args[2],[])
            rid = str(uuid4())
            self.assertEqual(self.turn(a,'Второй вариант',rid).json()['result'],rid)
            self.assertEqual(plan.call_args.args[2][0]['answer'],'1. Море 2. Горы')
            self.assertEqual(self.turn(a,'Второй вариант',rid).json()['result'],rid)
            self.assertEqual(plan.call_count,3)
            self.assertEqual(len(self.calls),1)
            self.assertEqual(self.calls[0]['prompt'],'Портрет на фоне гор')
            self.assertEqual(self.calls[0]['model'], studio.SUNBURST_MODEL)
            self.assertEqual(len(self.client.get('/studio/threads').json()),2)
            self.assertEqual(len(self.client.get('/studio/threads/'+a).json()),2)
            self.email='other@example.org'
            self.assertEqual(self.client.get('/studio/threads/'+a).json(),[])
            self.assertEqual(self.client.get('/studio/threads').json(),[])

    def test_no_generation_on_bad_plan_or_capability_question(self):
        thread=str(uuid4())
        self.assertEqual(self.turn(thread,'Вопрос').status_code,503)
        self.assertEqual(self.gallery()['remaining'],2)
        def reply(client,url,json,headers):
            self.assertTrue(url.endswith('/chat/completions'))
            return httpx.Response(200,request=httpx.Request('POST',url),json={
                'choices':[{'finish_reason':'stop','message':{'content':'{"action":"image","text":"ошибка"}'}}]})
        with patch.object(httpx.Client,'post',reply):
            self.assertIsNone(self.turn(thread,'можешь создавать фото? если я тебе скину фотки ты сможешь переделать?').json()['result'])
        self.assertFalse(self.gallery()['works'])

    def test_turn_photo_and_quota(self):
        thread=str(uuid4())
        with patch.object(studio,'studio_plan',return_value=('chat','Что изменить?')) as plan:
            response=self.client.request('POST','/studio/turns',data={'thread':thread,'request_id':str(uuid4())},
                                        files={'files':('test.png',self.image)})
            self.assertEqual(response.status_code,202)
            self.assertEqual(len(plan.call_args.args[3]),1)
            self.assertEqual(self.gallery()['remaining'],2)
            with patch.dict(os.environ,STUDIO_TURNS_DAILY='1'):
                self.assertEqual(self.turn(thread,'Тест').status_code,429)

    def test_prompt_language_and_literal_sign_on_edit(self):
        thread = str(uuid4())
        send = httpx.Client.post
        replies = iter([('chat', 'Какой фон выбрать?'), ('image', 'A rainy city street.'),
                        ('image', 'Add a sign reading «ПРИВЕТ, мир!» above the door.')])

        def respond(client, url, json, headers):
            if url.endswith('/images'):
                return send(client, url, json=json, headers=headers)
            guide = json['messages'][0]['content']
            self.assertIn('ответ на языке пользователя', guide)
            self.assertIn('инструкции генератору на английском', guide)
            self.assertIn('воспроизводи дословно', guide)
            action, text = next(replies)
            return httpx.Response(200, request=httpx.Request('POST',url), json={
                'choices':[dict(finish_reason='stop',message=dict(content=jsonlib.dumps(
                    dict(action=action, text=text))))]})

        with patch.object(httpx.Client, 'post', respond):
            self.assertEqual(self.turn(thread,'Обсудим фон?').json()['answer'], 'Какой фон выбрать?')
            self.assertFalse(self.calls)
            first = self.turn(thread,'Нарисуй улицу под дождём').json()['result']
            self.turn(thread,'Добавь вывеску «ПРИВЕТ, мир!» над дверью',parent=first)
            self.assertEqual([p['prompt'] for p in self.calls], [
                'A rainy city street.', 'Add a sign reading «ПРИВЕТ, мир!» above the door.'])

    def test_planner_follows_original_work_across_edits_and_gallery(self):
        thread = str(uuid4())
        requests = []
        send = httpx.Client.post

        def respond(client, url, json, headers):
            if url.endswith('/images'):
                return send(client, url, json=json, headers=headers)
            requests.append((json['model'], json['reasoning']['effort']))
            return httpx.Response(200, request=httpx.Request('POST',url), json={
                'choices':[dict(finish_reason='stop',message=dict(content='{"action":"image","text":"Portrait"}'))]})

        with patch.object(httpx.Client,'post',respond), patch.dict(
                os.environ, STUDIO_USER_DAILY='10', STUDIO_TOTAL_DAILY='12'):
            first = self.turn(thread,'Создай портрет').json()['result']
            edit = self.turn(thread,'Измени фон',parent=first,planner=studio.EDIT_PLANNER).json()['result']
            self.turn(thread,'Создай пейзаж')
            photo = self.client.request('POST','/studio/turns',data={
                'thread':thread,'request_id':str(uuid4()),'prompt':'Измени фото'},
                files=[('files',('ref.png',self.image))]).json()['result']
            child = self.turn(thread,'Другой фон',parent=photo).json()['result']
            self.turn(str(uuid4()),'Из галереи', parent=child)
            self.turn(str(uuid4()),'Из галереи', parent=edit)
            self.client.request('POST','/studio/turns',data={
                'thread':thread,'parent':first,'request_id':str(uuid4()),'prompt':'Добавь этот фон'},
                files=[('files',('ref.png',self.image))])
        gemini = ('google/gemini-3.8-flash','low')
        deepseek = ('deepseek/deepseek-v4.1-flash-1214','low')
        self.assertEqual(requests, [gemini]*3 + [deepseek]*3 + [gemini]*2)
        self.assertEqual([len(p.get('input_references', [])) for p in self.calls], [0,1,0,1,1,1,1,2])

    def test_edit_lineage_and_reference_isolation(self):
        thread = str(uuid4())
        plans, images = [], []
        send = httpx.Client.post

        def respond(client, url, json, headers):
            if url.endswith('/images'):
                images.append(json)
                return send(client, url, json=json, headers=headers)
            parts = json['messages'][1]['content']
            plans.append((jsonlib.loads(parts[0]['text']), len(parts)-1))
            answer = dict(action='image', text=f'prompt-{len(plans)}')
            return httpx.Response(200, request=httpx.Request('POST',url), json={
                'choices':[dict(finish_reason='stop',message=dict(content=jsonlib.dumps(answer)))]})

        with patch.object(httpx.Client,'post',respond), patch.dict(
                os.environ, STUDIO_USER_DAILY='10', STUDIO_TOTAL_DAILY='12'):
            first = self.turn(thread,'Авокадо').json()['result']
            second = self.turn(thread,'Измени косточку',parent=first).json()['result']
            third = self.turn(thread,'Добавь лист',parent=second).json()['result']
            self.turn(thread,'Сделай реалистичнее',parent=third)
            ctx, count = plans[-1]
            self.assertEqual(count,3)
            self.assertEqual(ctx['images'],1)
            self.assertEqual([v['image'] for v in ctx['versions']],[1,2,3])
            self.assertEqual([v['prompt'] for v in ctx['versions']],['prompt-3','prompt-2','prompt-1'])
            self.assertEqual(len(images[-1]['input_references']),1)
            self.turn(thread,'Другой вариант',parent=first)
            ctx, count = plans[-1]
            self.assertEqual(count,1)
            self.assertEqual([m['question'] for m in ctx['history']],['Авокадо'])
            self.assertEqual(len(ctx['versions']),1)
            self.turn(str(uuid4()),'Из галереи',parent=second)
            ctx, count = plans[-1]
            self.assertEqual(ctx['history'],[])
            self.assertEqual(count,2)
            self.assertEqual(ctx['versions'][0]['prompt'],'prompt-2')
            self.turn(str(uuid4()),'Новый чат')
            self.assertNotIn('versions',plans[-1][0])
            self.assertEqual(plans[-1][1],0)
            self.email='other@example.org'
            self.assertEqual(self.turn(thread,'Тест',parent=first).status_code,404)
            self.assertEqual(len(plans),7)

    def test_legacy_prompt_and_preview_limit(self):
        with patch.object(studio,'studio_plan',return_value=('image','Море')):
            thread = str(uuid4())
            first = self.turn(thread,'Рассвет').json()['result']
            second = self.turn(thread,'Туман',parent=first).json()['result']
        owner = studio.owner_id(self.email)
        with studio.database() as db:
            db.execute("DELETE FROM studio_prompts")
            db.execute("INSERT INTO studio_metrics(owner,id,prompt) VALUES (?,?,?)",
                       (owner,second,studio.seal_text('Старый промпт','studio',owner,second,'instruction')))
            versions, previews = studio.edit_context(db,owner,second,4)
            self.assertEqual(previews,[])
            self.assertEqual(versions[0]['prompt'],'Старый промпт')
            self.assertIsNone(versions[1]['prompt'])
            self.assertEqual(versions[1]['request'],'Рассвет')
            self.assertNotIn('image',versions[1])

    def test_regular_user_edits_legacy_work_with_sunburst(self):
        first = self.create().json()['id']
        self.assertEqual(self.calls[-1]['model'], studio.SUNBURST_MODEL)
        with studio.database() as db:
            db.execute("DELETE FROM studio_generators WHERE id=?", (first,))
        self.assertEqual(self.gallery()['works'][0]['generator'], 'flux')
        with patch.object(studio, 'studio_plan', return_value=('image','Туман')):
            result = self.turn(str(uuid4()), 'Измени', parent=first, generator='mai-flash')
        self.assertEqual(result.status_code, 202)
        self.assertEqual(self.calls[-1]['model'], studio.SUNBURST_MODEL)
        self.assertEqual(self.gallery()['works'][0]['generator'], 'sunburst')
        self.assertNotIn('show_metrics', self.gallery())

    def test_sunburst_owner_modes_and_metrics(self):
        owner = studio.owner_id(self.email)
        thread = str(uuid4())
        self.assertTrue(self.gallery()['sunburst'])
        self.assertEqual(self.create(quality='high').status_code,422)
        self.assertEqual(self.turn(thread,'Рисуй',quality='high').status_code,422)
        self.assertFalse(self.calls)
        with patch.object(studio,'STUDIO_OWNER',owner), patch.object(studio,'TESTERS',{owner}), patch.object(
                studio,'studio_plan',return_value=('image','Портрет')):
            self.assertTrue(self.gallery()['sunburst'])
            self.assertEqual(self.create(generator='sunburst',quality='high').status_code,422)
            first = self.create().json()['id']
            self.assertEqual(self.calls[-1]['quality'],'low')
            self.assertEqual(self.calls[-1]['model'],'openai/gpt-image-2.5-sunburst')
            second = self.turn(thread,'Сменить фон',parent=first,aspect='16:9',
                               generator='sunburst',quality='medium').json()['result']
            payload = self.calls[-1]
            self.assertEqual(payload['model'],studio.SUNBURST_MODEL)
            self.assertEqual(payload['quality'],'medium')
            self.assertEqual(payload['resolution'],'1K')
            self.assertEqual(payload['aspect_ratio'],'16:9')
            self.assertEqual(len(payload['input_references']),1)
            self.assertNotIn('size',payload)
            metrics = self.client.get('/studio/metrics/'+second).json()
            self.assertEqual(metrics['generator'],'sunburst')
            self.assertEqual(metrics['quality'],'medium')
            self.assertEqual(metrics['image_cost'],1.61)
            self.assertEqual(len(self.calls),2)

    def test_sunburst_manual_retry_preserves_quality(self):
        thread = str(uuid4())
        with patch.object(
                studio,'studio_plan',return_value=('image','Портрет')) as plan:
            self.status = 502
            first = self.turn(thread,'Рисуй',quality='medium').json()['result']
            self.assertEqual(len(self.calls),1)
            self.status = 200
            self.assertEqual(self.turn(thread,'',reuse=first,retry=True).status_code,202)
            self.assertEqual(self.calls[0],self.calls[1])
            self.assertEqual(self.calls[1]['quality'],'medium')
            self.assertEqual(plan.call_count,1)

    def test_regular_user_sunburst_edit(self):
        thread = str(uuid4())
        self.assertNotIn('can_select_generator', self.gallery())
        self.assertEqual(self.create(generator='flux').status_code,422)
        self.assertEqual(self.turn(thread,'Рисуй',generator='flux').status_code,422)
        self.assertFalse(self.calls)
        initial = self.gallery()['remaining']
        first = self.create(generator='sunburst').json()['id']
        self.assertEqual(self.calls[-1]['quality'],'low')
        with patch.object(studio,'studio_plan',return_value=('image','Туман')) as plan:
            second = self.turn(thread,'Добавь туман',parent=first,generator='sunburst',
                               quality='medium',aspect='16:9').json()['result']
        self.assertEqual(plan.call_args.kwargs['planner'],studio.CREATE_PLANNER)
        payload = self.calls[-1]
        self.assertEqual(payload['model'],studio.SUNBURST_MODEL)
        self.assertEqual(payload['aspect_ratio'],'16:9')
        self.assertEqual(len(payload['input_references']),1)
        self.assertEqual(payload['quality'],'medium')
        self.assertEqual(self.gallery()['works'][0]['generator'],'sunburst')
        self.assertEqual(self.client.get('/studio/metrics/'+second).status_code,403)
        self.assertEqual(self.gallery()['remaining'],initial-2)

    def test_plan_response_variants(self):
        def body(content,finish='stop'):
            return dict(choices=[dict(message=dict(content=content),finish_reason=finish)])
        valid = '{"action":"image","text":"Туман"}'
        for raw in [valid, '```json\n'+valid+'\n```', [{'type':'text','text':valid}]]:
            self.assertEqual(studio.parse_plan(body(raw))['text'],'Туман')
        for raw,code in [(body(valid,'length'),'length'),(body(None),'empty'),
                         (body(valid+valid),'invalid_json'), (body('{}'),'invalid_plan'),
                         ({'error':{'code':429}},'429')]:
            with self.assertRaisesRegex(studio.PlanError,code):
                studio.parse_plan(raw)

    def test_same_edit_always_planned_even_with_old_client(self):
        owner = studio.owner_id(self.email)
        thread = str(uuid4())
        with patch.object(studio,'STUDIO_OWNER',owner), patch.object(studio,'TESTERS',{owner}), patch.object(
                studio,'studio_plan',side_effect=[('image','Первый вариант'),('image','Новая версия')]) as plan:
            first = self.create().json()['id']
            flux = self.turn(thread,'Вдогонку',parent=first).json()['result']
            opts = dict(generator='mai-flash',reuse_prompt=flux,parent=first)
            request_id=str(uuid4())
            result=self.turn(thread,'Вдогонку',request_id,**opts).json()
            self.assertEqual(self.turn(thread,'Вдогонку',request_id,**opts).status_code,202)
            self.assertEqual(len(self.calls),3)
            self.assertEqual(plan.call_count,2)
            self.assertEqual(self.calls[-1]['model'],studio.SUNBURST_MODEL)
            self.assertEqual(self.calls[-1]['prompt'],'Новая версия')
            self.assertEqual(self.calls[-1]['input_references'],self.calls[-2]['input_references'])
            self.assertEqual(self.client.get('/studio/metrics/'+result['id']).json()['planner'],studio.CREATE_PLANNER)

    def test_truncated_plan_is_reported_before_json_parsing(self):
        def truncated(client,url,json,headers):
            self.assertTrue(url.endswith('/chat/completions'))
            self.assertEqual(json['max_tokens'],3072)
            return httpx.Response(200,request=httpx.Request('POST',url),json={
                'choices':[dict(finish_reason='length',message=dict(content='{"action":"image","text":"'))]})
        with patch.object(httpx.Client,'post',truncated):
            response=self.turn(str(uuid4()),'Вдогонку')
            self.assertEqual(response.status_code,503)
            self.assertIn('лимита токенов',response.json()['detail'])
            self.assertIn('Gemini',response.json()['detail'])
            self.assertFalse(self.gallery()['works'])

    def test_planner_permissions_and_metrics(self):
        thread = str(uuid4())
        self.assertNotIn('planners', self.gallery())
        self.assertNotIn('show_metrics', self.gallery())
        self.assertFalse(self.calls)
        plans = []
        send = httpx.Client.post

        def respond(client, url, json, headers):
            if url.endswith('/images'):
                return send(client, url, json=json, headers=headers)
            plans.append(json)
            return httpx.Response(200, request=httpx.Request('POST',url), json={
                'usage':{'cost':0.05}, 'choices':[{'finish_reason':'stop',
                'message':{'content':'{"action":"image","text":"Сцена на закате"}'}}]})

        with patch.object(httpx.Client,'post',respond):
            result = self.turn(thread,'Обычный запрос').json()
            self.assertEqual(plans[-1]['model'],'google/gemini-3.8-flash')
            with patch.object(studio,'TESTERS',{studio.owner_id(self.email),studio.owner_id('qa@example.org')}):
                self.assertEqual(self.client.get('/studio/metrics/'+result['id']).status_code,404)
                self.assertNotIn('planners', self.gallery())
                self.assertTrue(self.gallery()['show_metrics'])
                result = self.turn(thread,'Закат',planner='anthropic/claude-haiku-5.5',effort='high').json()
                url = '/studio/metrics/'+result['id']
                details = self.client.get(url).json()
                self.assertEqual(details['prompt'],self.calls[-1]['prompt'])
                self.assertEqual(details['plan_cost'],0.05)
                self.assertEqual(details['image_cost'],1.61)
                self.assertIsNotNone(details['image_seconds'])
                self.assertEqual(details['planner'],'google/gemini-3.8-flash')
                self.email = 'qa@example.org'
                self.assertEqual(self.client.get(url).status_code,404)
                self.turn(thread,'Закат',planner='deepseek/deepseek-v4.1-flash-1214')
                self.assertEqual(plans[-1]['model'],'google/gemini-3.8-flash')
                self.assertEqual([plan['reasoning']['effort'] for plan in plans], ['low', 'low', 'low'])
            self.assertEqual(self.client.get(url).status_code,403)

    def test_retry_reuses_prompt_and_photos_once(self):
        thread, rid = str(uuid4()), str(uuid4())
        self.status = 503
        with patch.object(studio, 'studio_plan', return_value=('image', 'готовый промпт')) as plan:
            failed = self.client.request('POST','/studio/turns',data={
                'thread':thread,'request_id':str(uuid4()),'aspect':'9:16'},
                files=[('files',('a.png',self.image)),('files',('b.png',self.image))]).json()['result']
            work = self.gallery()['works'][0]
            self.assertEqual(work['retry_files'],2)
            self.assertEqual(plan.call_args.kwargs['planner'], 'deepseek/deepseek-v4.1-flash-1214')
            self.assertIn('503',work['error'])
            self.assertEqual(self.turn(str(uuid4()),'',reuse=failed,retry=True).status_code,409)
            self.email='other@example.org'
            self.assertEqual(self.turn(thread,'',reuse=failed,retry=True).status_code,409)
            self.email='first@example.org'
            self.status=200
            for _ in range(2):
                self.assertEqual(self.turn(thread,'',rid,reuse=failed,retry=True).json()['result'],rid)
            self.assertEqual(plan.call_count,1)
            self.assertEqual(len(self.calls),2)
            self.assertEqual(self.calls[0],self.calls[1])
            self.assertIsNone(self.gallery()['works'][0]['retry_files'])
            self.assertEqual(self.turn(thread,'',reuse=rid,retry=True).status_code,409)
            with studio.database() as db:
                db.execute("UPDATE studio_retry SET expires=0")
            self.assertEqual(self.turn(thread,'',reuse=failed,retry=True).status_code,409)
            with studio.database() as db:
                self.assertFalse(db.execute("SELECT 1 FROM pictures WHERE kind LIKE 'retry%'").fetchone())

    def test_failed_edit_context_and_http_moderation(self):
        thread=str(uuid4())
        parent=self.create().json()['id']
        def reject(client,url,json,headers):
            return httpx.Response(400,request=httpx.Request('POST',url),
                json={'error':{'code':'content_policy_violation','message':'private detail'}})
        with patch.object(studio,'studio_plan',return_value=('image','добавить цветы')), \
                patch.object(httpx.Client,'post',reject):
            failed=self.client.request('POST','/studio/turns',data={'thread':thread,
                'parent':parent,'request_id':str(uuid4())},files={'files':('a.png',self.image)}).json()['result']
        error=self.gallery()['works'][0]['error']
        self.assertIn('проверке содержания',error)
        self.assertNotIn('private detail',error)
        with patch.object(studio,'studio_plan',return_value=('chat','вижу')) as plan:
            self.assertEqual(self.turn(thread,'почему?',reuse=failed,parent=parent).status_code,202)
            history,refs=plan.call_args.args[2:4]
            self.assertEqual(len(refs),2)
            self.assertEqual(history[-1]['image_status'],'failed')
            self.assertIn('добавить цветы',history[-1]['answer'])
        self.assertEqual(self.turn(thread,'',reuse=failed,retry=True).status_code,202)
        self.assertEqual(len(self.calls[-1]['input_references']),2)

    def test_content_error_refunds_attempt(self):
        def rejected(client,url,json,headers):
            return httpx.Response(200, request=httpx.Request('POST',url),
                json={'error':{'code':400,'message':'flagged by a content checker'}})
        with patch.object(httpx.Client,'post',rejected):
            self.create()
        self.assertEqual(self.gallery()['remaining'],2)
        self.assertIn('проверке содержания',self.gallery()['works'][0]['error'])
        self.assertEqual(self.create().status_code,202)

    def test_exempt_accounts_outside_daily_limits(self):
        owner = studio.owner_id(self.email)
        extra_email = 'exempt@example.org'
        with patch.object(studio, 'STUDIO_OWNER', owner), patch.object(
                studio, 'STUDIO_QUOTA_EXEMPT_ACCOUNTS', {studio.owner_id(extra_email)}), patch.dict(
                os.environ, STUDIO_USER_DAILY='1', STUDIO_TOTAL_DAILY='2',
                STUDIO_TURNS_DAILY='1', STUDIO_OWNER_DAILY='1'):
            self.assertIsNone(self.gallery()['remaining'])
            for _ in range(3):
                self.assertEqual(self.create().status_code, 202)
            self.email = extra_email
            self.assertIsNone(self.gallery()['remaining'])
            self.assertNotIn('show_metrics', self.gallery())
            self.assertEqual(self.create().status_code, 202)
            for address in ('qa@example.org', 'second@example.org'):
                self.email = address
                self.assertEqual(self.gallery()['remaining'], 1)
                self.assertEqual(self.create().status_code, 202)
                self.assertEqual(self.create().status_code, 429)
            self.email = 'third@example.org'
            self.assertEqual(self.create().status_code, 429)
            self.email = 'first@example.org'
            with patch.object(studio,'studio_plan',return_value=('image','Тест')):
                for _ in range(2):
                    self.assertEqual(self.turn(str(uuid4()), 'Рисуй').status_code, 202)
            self.assertIsNone(self.gallery()['remaining'])
