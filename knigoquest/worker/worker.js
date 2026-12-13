/* Сервер вопросов Книгоквеста для Cloudflare Workers.
   Сайт присылает текст глав, сервер просит Gemini составить вопросы на рассуждение
   и запоминает ответ: одинаковые главы обрабатываются только один раз.

   Настройки (Settings → Variables):
   GEMINI_KEY        секрет: ключ с aistudio.google.com/apikey
   CACHE             привязка к хранилищу KV
   ALLOWED_ORIGINS   адреса сайта через запятую, например https://login.github.io
   PER_IP_PER_DAY    сколько новых наборов вопросов в день на один адрес (по умолчанию 30)
   TOTAL_PER_DAY     сколько новых наборов в день на всех (по умолчанию 500)
   MODEL             модель Gemini; если пусто, берётся самая новая flash */

const GEMINI = "https://generativelanguage.googleapis.com/v1beta";
const MAX_TEXT = 200000;
let model = null;

// Задание составляется здесь, а не на сайте: иначе ключом можно было бы спрашивать у ИИ что угодно.
function reasoningPrompt(title, text, count) {
  return `Ты опытный учитель литературы. По тексту книги «${title}» составь ${count} вопросов на РАССУЖДЕНИЕ для школьника, который книгу уже прочитал.

Какие вопросы нужны (чередуй их):
- причина: почему так произошло, почему герой так поступил;
- мотив и чувства: чего герой хотел, что он почувствовал и из чего это видно;
- характер: какое качество героя показывает его поступок;
- последствие: к чему привело решение героя, что изменилось бы, поступи он иначе;
- сравнение двух героев или двух поступков;
- смысл: главная мысль эпизода, чему он учит.

Каким должен быть хороший вопрос:
- ответ нельзя найти простым поиском одного предложения: нужно связать несколько мест или сделать вывод;
- не спрашивай «кто сказал», «какое слово пропущено», «из какой главы» и другие вопросы на память о строчке;
- 4 варианта ответа своими словами, один верный и три правдоподобных: такие выберет тот, кто читал невнимательно или понял поверхностно;
- все варианты примерно одной длины, верный не должен выделяться;
- вопрос понятен сам по себе: герои названы по именам;
- опирайся только на этот текст.

Для каждого вопроса дай объяснение (1–2 предложения: почему ответ верный) и дословную цитату из текста, на которой держится вывод.
Пиши на языке книги. Ответь только JSON-массивом:
[{"chapter": номер главы, "question": "…", "options": ["…", "…", "…", "…"], "answer": номер верного варианта от 0 до 3, "explain": "…", "quote": "дословная цитата"}]

Текст:${text}`;
}

class Refusal extends Error {
  constructor(status, message) { super(message); this.status = status; }
}

async function sha256(text) {
  const hash = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(text));
  return [...new Uint8Array(hash)].map(b => b.toString(16).padStart(2, "0")).join("");
}

async function gemini(env, path, body) {
  const res = await fetch(GEMINI + path, {
    method: body ? "POST" : "GET",
    headers: { "x-goog-api-key": env.GEMINI_KEY, ...(body ? { "Content-Type": "application/json" } : {}) },
    body: body ? JSON.stringify(body) : undefined,
  });
  if (res.ok) return res.json();
  if (res.status === 429) throw new Refusal(429, "Бесплатный лимит ИИ на сегодня исчерпан. Попробуй позже.");
  console.log("Gemini", res.status, (await res.text()).slice(0, 500));
  throw new Refusal(502, "ИИ сейчас не отвечает. Попробуй позже.");
}

async function pickModel(env) {
  if (env.MODEL) return env.MODEL.startsWith("models/") ? env.MODEL : "models/" + env.MODEL;
  if (model) return model;
  const { models = [] } = await gemini(env, "/models?pageSize=200");
  const version = m => parseFloat(m.name.split("-")[1]) - (m.name.endsWith("lite") ? .01 : 0);
  const usable = models.filter(m => m.supportedGenerationMethods?.includes("generateContent")
    && /^models\/gemini-[\d.]+-flash(-lite)?$/.test(m.name)).sort((a, b) => version(b) - version(a));
  model = usable[0]?.name || "models/gemini-flash-latest";
  return model;
}

// Счётчики приблизительные (KV обновляется с задержкой), но от расхода лимита защищают.
async function checkLimits(env, ip) {
  const day = new Date().toISOString().slice(0, 10);
  const keys = [`rate:${day}:ip:${ip}`, `rate:${day}:all`];
  const [mine, all] = await Promise.all(keys.map(async k => Number(await env.CACHE.get(k)) || 0));
  if (mine >= Number(env.PER_IP_PER_DAY || 30)) throw new Refusal(429, "На сегодня с этого устройства вопросов уже много. Продолжим завтра!");
  if (all >= Number(env.TOTAL_PER_DAY || 500)) throw new Refusal(429, "Сегодня ИИ уже много поработал. Продолжим завтра!");
  return () => Promise.all([env.CACHE.put(keys[0], String(mine + 1), { expirationTtl: 172800 }),
    env.CACHE.put(keys[1], String(all + 1), { expirationTtl: 172800 })]);
}

async function questions(request, env, ctx) {
  let body;
  try { body = await request.json(); } catch (e) { throw new Refusal(400, "Неверный запрос."); }
  const title = String(body.title || "").slice(0, 300);
  const text = typeof body.text === "string" ? body.text : "";
  const count = Math.max(3, Math.min(Number(body.count) || 10, 15));
  if (text.length < 200) throw new Refusal(400, "Слишком короткий текст.");
  if (text.length > MAX_TEXT) throw new Refusal(413, "Слишком длинный текст.");

  const cacheKey = "q:" + await sha256(`${count}\n${title}\n${text}`);
  const cached = await env.CACHE.get(cacheKey, "json");
  if (cached) return { questions: cached, cached: true };

  const countUse = await checkLimits(env, request.headers.get("CF-Connecting-IP") || "unknown");
  const answer = await gemini(env, `/${await pickModel(env)}:generateContent`, {
    contents: [{ parts: [{ text: reasoningPrompt(title, text, count) }] }],
    generationConfig: { responseMimeType: "application/json" },
  });
  ctx.waitUntil(countUse());
  const raw = answer.candidates?.[0]?.content?.parts?.map(p => p.text || "").join("") || "";
  let list = null;
  try { list = JSON.parse(raw.slice(raw.indexOf("["), raw.lastIndexOf("]") + 1)); } catch (e) { /* ниже */ }
  list = Array.isArray(list) ? list.filter(q => q && typeof q === "object" && q.question && Array.isArray(q.options)) : [];
  if (list.length < 3) throw new Refusal(502, "ИИ ответил неудачно. Попробуй ещё раз.");
  // Цитаты проверяет сайт; здесь только запоминаем удачный ответ.
  ctx.waitUntil(env.CACHE.put(cacheKey, JSON.stringify(list)));
  return { questions: list, cached: false };
}

export default {
  async fetch(request, env, ctx) {
    const origin = request.headers.get("Origin") || "";
    const allowed = String(env.ALLOWED_ORIGINS || "").split(",").map(s => s.trim().replace(/\/+$/, "")).filter(Boolean);
    const originOk = !allowed.length || allowed.includes(origin);
    const headers = {
      "Access-Control-Allow-Origin": originOk && origin ? origin : allowed[0] || "*",
      "Access-Control-Allow-Methods": "POST, OPTIONS",
      "Access-Control-Allow-Headers": "Content-Type",
      "Access-Control-Max-Age": "86400",
      "Vary": "Origin",
    };
    const reply = (status, data) => new Response(JSON.stringify(data), { status, headers: { ...headers, "Content-Type": "application/json; charset=utf-8" } });
    if (request.method === "OPTIONS") return new Response(null, { status: 204, headers });
    if (new URL(request.url).pathname !== "/questions" || request.method !== "POST") return reply(404, { error: "Не найдено." });
    if (!originOk) return reply(403, { error: "Этому сайту сервер вопросов недоступен." });
    if (!env.GEMINI_KEY || !env.CACHE) return reply(500, { error: "Сервер вопросов ещё не настроен." });
    try {
      return reply(200, await questions(request, env, ctx));
    } catch (e) {
      if (e instanceof Refusal) return reply(e.status, { error: e.message });
      console.log(e && e.stack || e);
      return reply(500, { error: "Ошибка сервера вопросов." });
    }
  },
};
