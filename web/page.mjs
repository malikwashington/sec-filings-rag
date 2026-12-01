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

  if (form.tickers.length === 0) {
    errors.tickers = 'Choose at least one company.';
  } else if (form.tickers.length > limits.max_tickers) {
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
