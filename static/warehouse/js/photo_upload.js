"use strict";

/**
 * photo_upload.js
 * Зменшує фото в браузері, перш ніж форма його надішле.
 *
 * Фото з телефона важить 3–15 МБ: на мобільному інтернеті воно довго вантажиться, а сервер
 * приймає не більше 10 МБ. Зменшене важить до 1 МБ, і номери на накладній читаються.
 * HEIC з iPhone стає JPEG там, де браузер уміє його відкрити.
 *
 * Працює для всіх полів <input type="file" accept="image/*">. Обробники сторінок отримують
 * подію change уже зі зменшеним файлом.
 */
(function() {
    const SELECTOR = 'input[type="file"][accept^="image/"]';
    const ENOUGH_BYTES = 900 * 1024;
    const READY_TYPES = ['image/jpeg', 'image/png', 'image/webp', 'image/gif'];
    // Від найкращої якості до найменшої: зупиняємось, щойно файл достатньо малий
    const STEPS = [[2400, 0.82], [2000, 0.78], [1600, 0.72]];

    const jobs = new Map(); // поле -> Promise, поки фото готується

    async function decode(file) {
        if (window.createImageBitmap) {
            try { return await createImageBitmap(file); } catch (e) { /* пробуємо через <img> */ }
        }
        const url = URL.createObjectURL(file);
        try {
            const img = new Image();
            img.src = url;
            await img.decode();
            return img;
        } finally {
            URL.revokeObjectURL(url);
        }
    }

    function draw(source, maxSide, quality) {
        const width = source.naturalWidth || source.width;
        const height = source.naturalHeight || source.height;
        const scale = Math.min(1, maxSide / Math.max(width, height));
        const canvas = document.createElement('canvas');
        canvas.width = Math.max(1, Math.round(width * scale));
        canvas.height = Math.max(1, Math.round(height * scale));
        const context = canvas.getContext('2d');
        // JPEG не має прозорості: без тла прозорий PNG став би чорним
        context.fillStyle = '#fff';
        context.fillRect(0, 0, canvas.width, canvas.height);
        context.drawImage(source, 0, 0, canvas.width, canvas.height);
        return new Promise((resolve) => canvas.toBlob(resolve, 'image/jpeg', quality));
    }

    async function shrink(file) {
        const source = await decode(file);
        let blob = null;
        for (const [maxSide, quality] of STEPS) {
            blob = await draw(source, maxSide, quality);
            if (blob && blob.size <= ENOUGH_BYTES) break;
        }
        if (source.close) source.close();
        if (!blob) throw new Error('canvas.toBlob');
        const isReady = READY_TYPES.includes(file.type);
        if (isReady && blob.size >= file.size) return file;
        const name = file.name.replace(/\.[^.]*$/, '') || 'photo';
        return new File([blob], name + '.jpg', { type: 'image/jpeg' });
    }

    function showError(input, text) {
        const anchor = input.closest('label, .upload-box') || input;
        let box = anchor.nextElementSibling;
        if (!box || !box.hasAttribute('data-photo-error')) {
            if (!text) return;
            box = document.createElement('div');
            box.setAttribute('data-photo-error', '');
            box.setAttribute('role', 'alert');
            box.className = 'text-danger mt-2';
            anchor.after(box);
        }
        box.textContent = text;
    }

    function replaceFile(input, file) {
        if (file) {
            const transfer = new DataTransfer();
            transfer.items.add(file);
            input.files = transfer.files;
        } else {
            input.value = '';
        }
    }

    async function prepare(input, file) {
        const isReady = READY_TYPES.includes(file.type);
        try {
            const smaller = await shrink(file);
            if (input.files[0] !== file) return; // тим часом вибрали інше фото
            replaceFile(input, smaller);
        } catch (e) {
            if (input.files[0] !== file) return;
            // Звичайне фото надсилаємо як є, його перевірить сервер
            if (!isReady) {
                replaceFile(input, null);
                showError(input, 'Це фото не відкривається. Виберіть JPEG або PNG чи зробіть нове.');
            }
        }
        announce(input);
    }

    function announce(input) {
        input.dispatchEvent(new CustomEvent('change', { bubbles: true, detail: 'ready' }));
    }

    document.addEventListener('change', (event) => {
        const input = event.target;
        if (!(input instanceof HTMLInputElement) || !input.matches(SELECTOR)) return;
        if (event.detail === 'ready') return;

        showError(input, '');
        const file = input.files[0];
        if (!file) return;
        const isPhoto = file.type.startsWith('image/') || /\.(heic|heif)$/i.test(file.name);
        const isFine = READY_TYPES.includes(file.type) && file.size <= ENOUGH_BYTES;
        if (!isPhoto || isFine) return;

        event.stopImmediatePropagation();
        const job = prepare(input, file).finally(() => {
            if (jobs.get(input) === job) jobs.delete(input);
        });
        jobs.set(input, job);
    }, true);

    // Якщо кнопку натиснули раніше, ніж фото готове, форма чекає й надсилається сама
    document.addEventListener('submit', (event) => {
        const form = event.target;
        const pending = Array.from(jobs).filter(([input]) => input.form === form);
        if (!pending.length) return;
        event.preventDefault();
        event.stopImmediatePropagation();
        const submitter = event.submitter;
        Promise.all(pending.map(([, job]) => job)).then(() => {
            // Фото, яке не відкрилося, спершу треба замінити
            const failed = pending.some(([input]) => !input.files.length);
            if (!failed) form.requestSubmit(submitter || undefined);
        });
    }, true);
})();
