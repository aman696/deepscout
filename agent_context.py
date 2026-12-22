"""What the agent scout's model sees between its turns: status footer, loop warnings, shortening of old observations."""
import json

KEEP_FULL = 4                # most recent observations kept whole; older ones shrink to their first line


class ContextMixin:
    """AgentScout's view for the model; observe() appends one observation."""
    def _action_key(self, act):
        name = str(act.get('action', '')).strip().lower()
        args = act.get('args') if isinstance(act.get('args'), dict) else {}
        clean = {k: (' '.join(str(v).split()).lower() if isinstance(v, str) else v)
                 for k, v in args.items() if k not in ('thought', 'evidence')}
        # Include current page cursor so advancing through a long page with more/read isn't flagged as a loop.
        if name in ('more', 'read') and 'part' not in clean:
            pid = str(clean.get('page', '')).upper()
            if pid in self.opened:
                clean['_part'] = self.opened[pid]['part']
        return name + ':' + json.dumps(clean, sort_keys=True, ensure_ascii=False)

    @staticmethod
    def _error_sig(obs):
        if not obs: return ''
        first = obs.splitlines()[0].strip()
        for pfx in ('Could not open', 'Rejected:', 'Already opened', 'Unknown action',
                    'Empty query', 'No "', 'No pages opened', 'Page budget used', 'That site is blocked', 'That page was blocked'):
            if first.startswith(pfx):
                return first[:120]
        if 'is not a result or link' in first or 'is not an opened page' in first:
            return first[:120]
        return ''

    def _check_loop(self, act, obs):
        """Track repeated actions/errors. Returns (hint_text, should_stop)."""
        aname = act.get('action', '').strip().lower()
        if aname in ('finish', 'status'):
            return '', False
        key = self._action_key(act)
        self.recent_actions.append(key)
        count = self.recent_actions.count(key)
        err = self._error_sig(obs)
        if err:
            self.recent_errors.append(err)
        err_count = self.recent_errors.count(err) if err else 0
        if count >= 3 and self.job.get('loop_stop', True):
            self.event('loop_stop', action=aname, count=count)
            return '', True
        hints = []
        if count == 2:
            self.loop_hints += 1
            self.event('loop_hint', loop_type='action', action=aname, count=count)
            hints.append('LOOP WARNING: you already ran that exact action and arguments. Pick a different query/link, extract notes, or finish.')
        if err and err_count >= 2:
            self.loop_hints += 1
            self.event('loop_hint', loop_type='error', error=err[:80], count=err_count)
            hints.append(f'REPEATED ERROR ({err_count}x): change strategy instead of retrying the same failing step.')
        return '\n'.join(hints), False

    def status_line(self):
        b = self.budget
        if b['steps'] - self.steps == 3: tail = ' · 3 steps left: save your notes now, then finish'
        else: tail = ''
        q = ', '.join(f'{k} {self.used[k]}/{b["queries"][k]}' for k in ('web', 'onion') if b['queries'][k])
        sq = ''
        if self.subquestions:
            done_sq = sum(1 for x in self.subquestions if x['status'] == 'answered')
            sq = f' · sub-qs {done_sq}/{len(self.subquestions)}'
        n_total = len(self.notes) + len(self.pending)
        return f'[step {self.steps}/{b["steps"]} · searches {q} · pages {len(self.pages)}/{b["pages"]} · notes {n_total}{sq}]{tail}'

    def state_block(self):
        """Compact, deterministic harness-owned status footer appended at the tail (never inside the system prefix)."""
        lines = [self.status_line()]
        if self.subquestions:
            mark = {'answered': '[x]', 'partial': '[~]', 'open': '[ ]'}
            for sq in self.subquestions[:6]:
                lines.append(f'  {mark.get(sq["status"], "[ ]")} {sq["q"][:100]}')
        if self.recent_errors:
            seen = []
            for e in reversed(self.recent_errors):
                if e not in seen: seen.append(e)
                if len(seen) >= 2: break
            lines.append('  Dead ends: ' + ' | '.join(x[:80] for x in reversed(seen)))
        if self.total_turns >= 3:
            lines.append(f'  Format OK: {self.valid_turns}/{self.total_turns}' + (f' · loop hints: {self.loop_hints}' if self.loop_hints else ''))
        return '\n'.join(lines)

    @staticmethod
    def _prompt_chars(msgs):
        total = 0
        for m in msgs:
            c = m.get('content')
            if isinstance(c, str): total += len(c)
        return total

    def _mask_old_observations(self, msgs):
        obs = sorted(self.obs_short)
        for i in obs[:-KEEP_FULL]:
            if i < len(msgs):
                msgs[i]['content'] = self.obs_short.pop(i)
                self.compactions += 1

    def observe(self, msgs, text):
        content = f'{self.state_block()}\n{text}'
        msgs.append({'role': 'user', 'content': content})
        first_line = (text.splitlines()[0] if text else '')[:300]
        self.obs_short[len(msgs) - 1] = f'{self.status_line()}\n{first_line} (shortened)'
        if not self.append_only:
            self._mask_old_observations(msgs)
        elif self.compact_after_chars > 0 and self._prompt_chars(msgs) > self.compact_after_chars:
            self.event('context_compacted', chars=self._prompt_chars(msgs), kept=KEEP_FULL)
            self._mask_old_observations(msgs)
