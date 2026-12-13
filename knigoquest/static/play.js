// Прохождение викторины: вопрос → ответ → цитата из книги → следующий вопрос.
(() => {
  const { questions, game, upto, resultUrl } = window.QUIZ;
  const $ = id => document.getElementById(id);

  let index = 0;
  let score = 0;
  let answered = false;
  const mistakes = [];

  function renderParts(el, parts) {
    el.textContent = '';
    for (const [text, marked] of parts) {
      if (marked) {
        const m = document.createElement('mark');
        m.textContent = text;
        el.appendChild(m);
      } else {
        el.appendChild(document.createTextNode(text));
      }
    }
  }

  function renderBody(el, text) {
    // «___» в вопросе «Кто пропущен?» показываем как пустую плашку.
    el.textContent = '';
    text.split('___').forEach((piece, i) => {
      if (i > 0) {
        const gap = document.createElement('span');
        gap.className = 'gap';
        gap.textContent = '?';
        el.appendChild(gap);
      }
      el.appendChild(document.createTextNode(piece));
    });
  }

  function show() {
    const q = questions[index];
    answered = false;
    $('counter').textContent = `Вопрос ${index + 1} из ${questions.length} · ${score} верно`;
    $('bar').style.width = (100 * index / questions.length) + '%';
    $('prompt').textContent = q.prompt;

    const body = $('body');
    body.hidden = !q.body;
    if (q.body) renderBody(body, q.body);

    const options = $('options');
    options.textContent = '';
    options.classList.toggle('long', q.options.some(o => o.length > 60));
    q.options.forEach((text, i) => {
      const btn = document.createElement('button');
      btn.className = 'option';
      btn.type = 'button';
      btn.innerHTML = '<span class="key"></span><span class="text"></span>';
      btn.querySelector('.key').textContent = i + 1;
      btn.querySelector('.text').textContent = text;
      btn.addEventListener('click', () => answer(i));
      options.appendChild(btn);
    });

    $('reveal').hidden = true;
    $('question').classList.remove('right', 'wrong');
    $('question').scrollIntoView({ block: 'nearest', behavior: 'smooth' });
  }

  function answer(i) {
    if (answered) return;
    answered = true;
    const q = questions[index];
    const ok = i === q.answer;
    if (ok) score++;
    else mistakes.push({ q, chosen: i });

    [...$('options').children].forEach((btn, j) => {
      btn.disabled = true;
      if (j === q.answer) btn.classList.add('correct');
      else if (j === i) btn.classList.add('incorrect');
    });

    $('question').classList.add(ok ? 'right' : 'wrong');
    $('verdict').textContent = ok ? 'Верно!' : 'Не совсем.';
    renderParts($('reveal-text'), q.reveal);
    $('note').textContent = [q.note, q.where].filter(Boolean).join(' · ');
    $('counter').textContent = `Вопрос ${index + 1} из ${questions.length} · ${score} верно`;
    $('next').textContent = index + 1 < questions.length ? 'Дальше' : 'Результат';
    $('reveal').hidden = false;
    $('next').focus({ preventScroll: true });
  }

  function verdict(share) {
    if (share === 1) return 'Идеально! Ты знаешь эту книгу наизусть.';
    if (share >= 0.8) return 'Отлично! Книга прочитана внимательно.';
    if (share >= 0.5) return 'Неплохо, но кое-что стоит перечитать.';
    return 'Похоже, пора вернуться к книге — ошибки ниже подскажут, куда смотреть.';
  }

  function finish() {
    $('question').hidden = true;
    $('bar').style.width = '100%';
    $('counter').textContent = `${score} из ${questions.length}`;
    $('final-score').textContent = `${score} / ${questions.length}`;
    $('final-verdict').textContent = verdict(score / questions.length);

    const box = $('mistakes');
    if (mistakes.length) {
      const h = document.createElement('h2');
      h.textContent = 'Разбор ошибок';
      box.appendChild(h);
      for (const { q, chosen } of mistakes) {
        const item = document.createElement('div');
        item.className = 'mistake';
        item.innerHTML = '<p class="small muted where"></p><blockquote></blockquote>' +
          '<p class="small"><span class="was"></span> → <b class="right-answer"></b></p>';
        item.querySelector('.where').textContent = q.prompt + ' · ' + q.where;
        renderParts(item.querySelector('blockquote'), q.reveal);
        const short = s => (s.length > 70 ? s.slice(0, 70) + '…' : s);
        item.querySelector('.was').textContent = 'твой ответ: ' + short(q.options[chosen]);
        item.querySelector('.right-answer').textContent = short(q.options[q.answer]);
        box.appendChild(item);
      }
    }
    $('finish').hidden = false;

    fetch(resultUrl, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ game, upto, score, total: questions.length }),
    }).catch(() => {});
  }

  $('next').addEventListener('click', () => {
    index++;
    if (index < questions.length) show();
    else finish();
  });

  document.addEventListener('keydown', e => {
    if (!$('finish').hidden) return;
    const n = parseInt(e.key, 10);
    if (!answered && n >= 1 && n <= questions[index].options.length) answer(n - 1);
    else if (answered && e.key === 'Enter' && document.activeElement !== $('next')) $('next').click();
  });

  show();
})();
