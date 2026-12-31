-- Куда можно отправлять сохранённый токен (2026-12-31): JSON-список хостов («huggingface.co», «civitai.com»).
-- NULL — только Hugging Face (HF_ENDPOINT): так работают и токены, созданные раньше. Токен для Civitai нужно
-- один раз привязать к civitai.com («Веса» → «Токены» или PATCH /hf/tokens/{id}).
ALTER TABLE hf_token ADD COLUMN hosts TEXT;
