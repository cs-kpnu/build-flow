"use strict";

/**
 * confirm_receipt.js
 * Логіка для сторінки прийому товару.
 * Відповідає за:
 * 1. Відображення прев'ю фотографії накладної/товару.
 * 2. Перемикання інтерфейсу між режимами "Оприбуткувати" та "Повернути постачальнику".
 * 3. Показ прапорця "Решти не буде", коли привезли не все.
 * 4. Запитання, коли приймають більше, ніж замовлено (зайвий нуль у кількості).
 * 5. Захист від подвійного натискання кнопки.
 */

window.ConfirmReceipt = {
    
    init: function() {
        this.initPhotoPreview();
        this.initExcessCheck();
        this.initRejectToggle();
        this.initSubmitGuard();
    },

    /**
     * Налаштування прев'ю фото з input[type=file] (камери)
     */
    initPhotoPreview: function() {
        const fileInput = document.getElementById('cameraInput');
        const previewImg = document.getElementById('previewImg');
        const previewContainer = document.getElementById('previewContainer');
        const cameraLabel = document.getElementById('cameraLabel');
        const cameraText = document.getElementById('cameraText');

        // Якщо елементів немає на сторінці - виходимо
        if (!fileInput) return;

        fileInput.addEventListener('change', function() {
            if (this.files && this.files[0]) {
                const file = this.files[0];
                const reader = new FileReader();

                reader.onload = function(e) {
                    // Показуємо картинку
                    if (previewImg) previewImg.src = e.target.result;
                    if (previewContainer) previewContainer.style.display = 'block';
                    
                    // Оновлюємо стиль кнопки
                    if (cameraLabel) cameraLabel.classList.add('active');
                    if (cameraText) cameraText.innerText = "Перезняти фото";
                };

                reader.readAsDataURL(file);
            } else {
                // Фото прибрали або воно не відкрилося
                if (previewContainer) previewContainer.style.display = 'none';
                if (cameraLabel) cameraLabel.classList.remove('active');
                if (cameraText) cameraText.innerText = "Натисніть, щоб зробити фото";
            }
        });
    },

    /**
     * Якщо кількість більша за залишок по заявці, просить підтвердити її прапорцем.
     * Сервер перевіряє те саме, але тоді довелося б фотографувати накладну знову.
     */
    initExcessCheck: function() {
        const block = document.getElementById('block-excess');
        const list = document.getElementById('excessList');
        const confirmBox = document.getElementById('confirmExcess');
        const actReject = document.getElementById('actReject');
        const qtyInputs = document.querySelectorAll('.item-qty-input');
        if (!block || !list || !confirmBox) return;

        const format = (number) => number.toLocaleString('uk-UA', { maximumFractionDigits: 3 });

        const update = () => {
            const rejected = Boolean(actReject && actReject.checked);
            const lines = rejected ? [] : Array.from(qtyInputs)
                .filter((input) => Number(input.value || 0) > Number(input.dataset.remaining || 0))
                .map((input) => {
                    const line = document.createElement('div');
                    line.textContent = `${input.dataset.name}: чекаємо ${format(Number(input.dataset.remaining))}, `
                        + `приймаєте ${format(Number(input.value))} ${input.dataset.unit}`;
                    return line;
                });
            list.replaceChildren(...lines);
            block.style.display = lines.length ? '' : 'none';
            confirmBox.required = lines.length > 0;
            // Згода стосувалася попередньої кількості
            confirmBox.checked = false;
        };

        qtyInputs.forEach((input) => input.addEventListener('input', update));
        if (actReject) actReject.addEventListener('change', update);
        update();
    },

    /**
     * Логіка перемикача "Це повернення / відмова?"
     */
    initRejectToggle: function() {
        const actReject = document.getElementById('actReject');
        const submitBtn = document.getElementById('mainSubmitBtn');
        const rejectBlock = document.getElementById('block-reject');
        const closeBlock = document.getElementById('block-close');
        const closeOrder = document.getElementById('closeOrder');
        const qtyInputs = document.querySelectorAll('.item-qty-input');

        if (!actReject || !submitBtn || !rejectBlock) return;

        // Прапорець "Решти не буде" потрібен, лише коли привезли не все
        const updateCloseBlock = () => {
            if (!closeBlock || !closeOrder) return;
            const isPartial = Array.from(qtyInputs).some(
                (input) => Number(input.value || 0) < Number(input.dataset.remaining || 0)
            );
            const show = isPartial && !actReject.checked;
            closeBlock.style.display = show ? '' : 'none';
            closeOrder.disabled = !show;
        };

        const updateState = () => {
            // При поверненні кількість не вводять
            qtyInputs.forEach((input) => { input.disabled = actReject.checked; });
            updateCloseBlock();

            if (actReject.checked) {
                // РЕЖИМ: ПОВЕРНЕННЯ
                rejectBlock.style.display = 'block';
                
                // Змінюємо стиль кнопки на червоний
                submitBtn.classList.remove('btn-success');
                submitBtn.classList.add('btn-danger');
                submitBtn.innerHTML = '<i class="bi bi-x-circle me-2"></i> ПОВЕРНУТИ ПОСТАЧАЛЬНИКУ';
            } else {
                // РЕЖИМ: ОПРИБУТКУВАННЯ (за замовчуванням)
                rejectBlock.style.display = 'none';
                
                // Змінюємо стиль кнопки на зелений
                submitBtn.classList.remove('btn-danger');
                submitBtn.classList.add('btn-success');
                submitBtn.innerHTML = '<i class="bi bi-box-seam me-2"></i> ОПРИБУТКУВАТИ';
            }
        };

        // Слухаємо зміни чекбокса
        actReject.addEventListener('change', updateState);
        qtyInputs.forEach((input) => input.addEventListener('input', updateCloseBlock));

        // Встановлюємо початковий стан (на випадок, якщо браузер запам'ятав стан чекбокса при перезавантаженні)
        updateState();
    },

    /**
     * Блокує кнопку після надсилання, щоб подвійне натискання не створило два прийоми
     */
    initSubmitGuard: function() {
        const form = document.getElementById('receiptForm');
        const submitBtn = document.getElementById('mainSubmitBtn');
        if (!form || !submitBtn) return;

        form.addEventListener('submit', () => { submitBtn.disabled = true; });
        // Повернення кнопкою "Назад" показує збережену сторінку: розблоковуємо кнопку
        window.addEventListener('pageshow', () => { submitBtn.disabled = false; });
    }
};

// Ініціалізація (якщо скрипт підключено без defer, але зазвичай викликається з шаблону)
// document.addEventListener('DOMContentLoaded', function() {
//     if (window.ConfirmReceipt) window.ConfirmReceipt.init();
// });