"""Talking to Qwen through cachy's relay: plain chat, no tools, one JSON object per answer."""
import json, os, urllib.request

MODEL = os.environ.get('SCOUT_MODEL', 'qwen4-35b-a3b-ud-iq3_xxs')
RELAY = os.environ.get('SCOUT_RELAY', 'http://127.0.0.1:8095/v1/chat/completions')
# Task-specific LLM execution profiles: (temperature, default reasoning_effort).
# Deterministic extraction/verification stays off + low temp; planning/gaps/synthesis can opt into thinking via job['thinking_effort'].
LLM_PROFILES = {
    'summarize': (0.1, 'off'), 'summarize-part2': (0.1, 'off'), 'support': (0.0, 'off'),
    'choose': (0.1, 'off'), 'verify': (0.0, 'off'), 'route': (0.0, 'off'),
    'plan': (0.2, 'off'), 'plan-retry': (0.2, 'off'), 'gaps': (0.2, 'off'),
    'report': (0.2, 'off'), 'agent': (0.2, 'off'),
}
THINKING_TASKS = {'plan', 'gaps', 'report'}


def first_json(text):
    """The first complete JSON object in text; trailing extra braces or prose are ignored."""
    dec = json.JSONDecoder(); i = text.find('{')
    while i != -1:
        try: return dec.raw_decode(text, i)[0]
        except ValueError: i = text.find('{', i + 1)
    return None


def all_json(text):
    """All non-overlapping top-level JSON objects in text (used to detect multi-action turns)."""
    dec = json.JSONDecoder(); out = []; i = text.find('{')
    while i != -1:
        try:
            obj, end = dec.raw_decode(text, i)
            out.append(obj)
            i = text.find('{', end)
        except ValueError:
            i = text.find('{', i + 1)
    return out


class ChatMixin:
    """Scout's model side: ask() is the only way the script scout talks to Qwen."""
    def llm_profile(self, task):
        temp, eff = LLM_PROFILES.get(task or '', (0.2, 'off'))
        if task in THINKING_TASKS and self.job.get('thinking_effort') in ('low', 'medium', 'high', 'xhigh', 'minimal'):
            eff = self.job['thinking_effort']
        return temp, eff

    def _relay_chat(self, messages, max_tokens, task=None):
        temp, eff = self.llm_profile(task)
        payload = {'model': MODEL, 'messages': messages, 'max_tokens': max_tokens, 'temperature': temp,
                   'reasoning_effort': eff, 'chat_template_kwargs': {'enable_thinking': eff != 'off'}}
        body = json.dumps(payload).encode()
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))      # the relay is local, never proxied
        req = urllib.request.Request(RELAY, data=body, headers={'Content-Type': 'application/json'})
        with opener.open(req, timeout=900) as r: j = json.loads(r.read())
        u = j.get('usage') or {}
        return j['choices'][0]['message'].get('content') or '', u.get('prompt_tokens', 0), u.get('completion_tokens', 0)

    def _call_chat(self, msgs, max_tokens, task=None):
        if self.chat == self._relay_chat:
            return self._relay_chat(msgs, max_tokens, task=task)
        return self.chat(msgs, max_tokens)

    def ask(self, task, prompt, max_tokens=1500):
        """One JSON answer from Qwen. Retries once with the parse error; returns {} if it still fails."""
        sysmsg = ('You are the research scout of a privacy and journalism tool. You cannot browse or run anything yourself; '
                  'a program does that and shows you the results. Answer with ONE JSON object only, no prose, no code fences.')
        msgs = [{'role': 'system', 'content': sysmsg}, {'role': 'user', 'content': prompt}]
        for attempt in (1, 2):
            self.check_time()
            t = self.clock()
            try: text, pt, ct = self._call_chat(msgs, max_tokens, task=task)
            finally: self.timing['model_s'] += self.clock() - t
            self.calls += 1; self.tokens['prompt'] += pt; self.tokens['completion'] += ct
            self.transcript.write(json.dumps({'task': task, 'attempt': attempt, 'prompt': prompt[:20000], 'answer': text[:20000]}) + '\n')
            obj = first_json(text)
            if isinstance(obj, dict): return obj
            msgs += [{'role': 'assistant', 'content': text[:4000]}, {'role': 'user', 'content': 'That was not one valid JSON object. Reply again with only the JSON object.'}]
        self.event('bad_json', task=task); return {}
