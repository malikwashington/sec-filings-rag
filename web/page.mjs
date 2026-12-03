export function filterCompanies(companies, text, limit = 50) {
  const query = text.trim().toLowerCase();
  const ordered = [...companies].sort((a, b) => {
    if (a.ticker < b.ticker) return -1;
    if (a.ticker > b.ticker) return 1;
    return 0;
  });
  const tickerMatches = [];
  const nameMatches = [];
  for (const company of ordered) {
    if (company.ticker.toLowerCase().startsWith(query)) {
      tickerMatches.push(company);
    } else if (company.name.toLowerCase().includes(query)) {
      nameMatches.push(company);
    }
  }
  const matches = tickerMatches.concat(nameMatches);
  const total = matches.length;
  const shown = matches.slice(0, limit);
  const note = shown.length < total ? `Showing ${shown.length} of ${total}. Type to narrow.` : '';
  return {shown, total, note};
}

export function validateForm(form, limits) {
  const errors = {};
  const question = form.question.trim();
  const period = form.period.trim();

  if (form.tickers.length > limits.max_tickers) {
    errors.tickers = `Choose at most ${limits.max_tickers} companies.`;
  }
  if (form.forms.length === 0) {
    errors.forms = 'Choose at least one kind of filing.';
  }
  if (question === '') {
    errors.question = 'Type a question.';
  } else if ([...question].length > limits.max_question_chars) {
    errors.question = `The question is too long (${limits.max_question_chars} characters at most).`;
  }
  if (period.length > limits.max_period_chars || /[^A-Za-z0-9 ,/-]/.test(period)) {
    errors.period = 'Use letters, numbers and spaces in the period.';
  }
  return errors;
}

export function buildAskBody(form, submissionId) {
  return {
    question: form.question.trim(),
    tickers: [...form.tickers],
    forms: [...form.forms],
    period: form.period.trim(),
    submission_id: submissionId,
  };
}

export function reportAddress(id) {
  return 'report.html?id=' + encodeURIComponent(id);
}

export function reportIdFrom(search) {
  return new URLSearchParams(search).get('id') || null;
}

export function nextState(state, event) {
  switch (event.type) {
    case 'loaded':
      if (state === 'loading') {
        if (!event.asking) return 'view_only';
        return event.valid ? 'ready' : 'invalid';
      }
      break;
    case 'load_failed':
      if (state === 'loading') return 'error';
      break;
    case 'form_changed':
      if (['ready', 'invalid', 'done_ok', 'done_failed', 'error'].includes(state)) {
        return event.valid ? 'ready' : 'invalid';
      }
      break;
    case 'accepted':
      if (state === 'ready') return 'asking';
      break;
    case 'poll':
      if (state === 'asking' && event.status === 'done') {
        if (event.record_status === 'ok') return 'done_ok';
        if (event.record_status === 'failed') return 'done_failed';
      }
      break;
    case 'request_failed':
      if (state === 'ready' || state === 'asking') return 'error';
      break;
    case 'ask_again':
      if (state === 'done_failed') return 'ready';
      break;
  }
  return state;
}

function providerWords(detail) {
  switch (detail) {
    case 'timeout':
      return 'The model took too long. Nothing was charged twice: one request was sent. Try again.';
    case 'connection':
      return 'Could not reach the model provider. Check the network.';
    case 'http_401':
    case 'http_403':
      return 'The provider refused the key.';
    case 'http_429':
      return 'The provider is rate-limiting or the account is out of credit.';
    case 'http_400':
      return 'The provider rejected the request. See the server log.';
    case 'not_json':
      return "The provider's answer could not be read.";
    case 'error':
    case 'incomplete':
    case 'no_output':
      return 'The model did not finish its answer.';
    case 'tools_unreachable':
      return 'The model could not reach the filing tools. Check the tunnel.';
    case 'approval_requested':
      return 'The model asked for an approval. This is a configuration fault.';
    case 'refusal':
      return 'The model declined to answer.';
    default:
      if (/^http_[0-9]{3}$/.test(detail)) return 'The provider answered with an error.';
      return 'The model provider returned an error.';
  }
}

function failureWords(poll) {
  switch (poll?.failure) {
    case 'provider_error':
      return providerWords(poll.detail);
    case 'ledger_mismatch':
      return 'The page and the tool server are using different ledger files. Restart both with the same --ledger.';
    case 'tools_refused':
      return 'The tool server refused this question (wrong token or expired key). Tell the operator.';
    case 'budget_spent':
      return 'The model asked for more filing data than one question allows. '
        + 'Ask about fewer companies or a narrower topic.';
    case 'schema_mismatch':
      return "The model's answer was not in the agreed format, so nothing is shown.";
    case 'store_mismatch':
    case 'store_unavailable':
      return 'The filing store changed or could not be read. Tell the operator.';
    case 'internal_error':
      return 'Something went wrong on this server. Tell the operator.';
    default:
      return '';
  }
}

// Exclusive P25 and P90 of total seconds divided by round count, from 13 records on 2026-12-02.
const lowSecondsPerRound = 3.9044935;
const highSecondsPerRound = 18.5561376;

function waitRange(rounds) {
  const low = Math.max(10, 5 * Math.floor(rounds * lowSecondsPerRound / 5));
  const high = 5 * Math.ceil(rounds * highSecondsPerRound / 5);
  return `${low} to ${high} seconds`;
}

export function waitWords(rounds) {
  return `Usually ${waitRange(rounds)}.`;
}

export function statusWords(state, poll) {
  switch (state) {
    case 'loading':
      return 'Loading the company list…';
    case 'view_only':
      return 'Asking is switched off on this server.';
    case 'asking': {
      if (!Number.isFinite(poll?.seconds)) return 'Asking…';
      const seconds = Math.trunc(poll.seconds);
      const unit = seconds === 1 ? 'second' : 'seconds';
      const rounds = poll.rounds ?? 3;
      return `Asking the model. It is reading the filings. ${seconds} ${unit} so far. `
        + `With ${rounds} ${rounds === 1 ? 'round' : 'rounds'} this usually takes ${waitRange(rounds)}.`;
    }
    case 'done_ok':
      if (poll?.outcome === 'partial') return 'Part of this answer could not be supported and was left out.';
      if (poll?.outcome === 'not_found') return 'Nothing in the chosen filings answered this.';
      return '';
    case 'done_failed': {
      const detail = failureWords(poll);
      return detail ? `This question failed. ${detail}` : 'This question failed.';
    }
    case 'error':
      if (poll?.status === 429 && poll.error === 'busy') return 'Another question is running. Wait for it to finish.';
      if (poll?.status === 400 && typeof poll.message === 'string') return poll.message;
      return 'Could not reach the server on this computer. Is it still running?';
    default:
      return '';
  }
}
