/**
 * order_prices.js — постачальники й ціни на сторінці заявки.
 * Підставляє ціну з прайсу вибраного постачальника, рахує суми
 * й дозволяє дописати нового постачальника просто у списку.
 */
(function () {
    const form = document.getElementById('pricesForm');
    if (!form) return;

    const money = new Intl.NumberFormat('uk-UA', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
    const rows = Array.from(form.querySelectorAll('.price-row'));
    const totalEl = document.getElementById('pricesTotal');

    function parse(value) {
        const text = value.replace(/\s/g, '').replace(',', '.');
        return text === '' ? NaN : Number(text);
    }

    function recalc() {
        let total = 0;
        let known = false;
        rows.forEach(function (row) {
            const price = parse(row.querySelector('.price-input').value);
            const cell = row.querySelector('.row-total');
            if (!(price > 0)) {
                cell.textContent = '—';
                return;
            }
            const sum = Math.round(price * Number(row.dataset.quantity) * 100) / 100;
            cell.textContent = money.format(sum);
            total += sum;
            known = true;
        });
        totalEl.textContent = known ? money.format(total) : '—';
    }

    rows.forEach(function (row) {
        const select = row.querySelector('.supplier-select');
        const input = row.querySelector('.price-input');
        // Прайс читаємо до Tom Select: він перебудовує список
        const prices = {};
        select.querySelectorAll('option[data-price]').forEach(function (option) {
            prices[option.value] = option.dataset.price;
        });
        // Ціну, вписану вручну, не перезаписуємо
        let suggested = input.value === '' || input.value === prices[select.value];

        input.addEventListener('input', function () {
            suggested = input.value === '';
            recalc();
        });
        select.addEventListener('change', function () {
            if (!suggested) return;
            input.value = prices[select.value] || '';
            recalc();
        });

        if (window.TomSelect) {
            new TomSelect(select, {
                plugins: ['dropdown_input'],
                allowEmptyOption: true,
                maxOptions: null,
                sortField: [{ field: '$order' }, { field: '$score' }],
                createFilter: function (text) { return text.trim().length > 0 && text.trim().length <= 100; },
                create: function (text) { return { value: 'new:' + text.trim(), text: text.trim() }; },
                render: {
                    option_create: function (data, escape) {
                        return '<div class="create">Додати постачальника «<strong>' + escape(data.input) + '</strong>»</div>';
                    },
                    no_results: null
                }
            });
        }
    });

    // Повторне натискання не має надсилати форму двічі
    const submit = form.querySelector('button[type="submit"]');
    form.addEventListener('submit', function () { submit.disabled = true; });
    window.addEventListener('pageshow', function () { submit.disabled = false; });

    recalc();
})();
