// static/js/global_search.js
(function() {
    const search = document.getElementById('globalSearch');
    const registry = document.getElementById('registry');
    if (!search || !registry) return;

    const institutions = document.getElementById('institutions');
    const cards = document.querySelectorAll('.school-card');
    const rows = registry.querySelectorAll('.table-row[data-id]');
    const empty = registry.querySelector('.search-empty');
    const normalize = text => text.trim().toLowerCase().replaceAll('ё', 'е');

    function filter() {
        const term = normalize(search.value);
        const matches = new Set();
        for (const card of cards) {
            const title = card.querySelector('.school-title').textContent;
            card.hidden = !normalize(title).includes(term) && !normalize(card.dataset.name).includes(term);
            if (!card.hidden) matches.add(card.dataset.id);
        }
        if (institutions) institutions.hidden = Boolean(term) && !matches.size;

        let found = false;
        for (const row of rows) {
            row.hidden = !matches.has(row.dataset.institution) && !normalize(row.textContent).includes(term);
            if (row.hidden) {
                row.classList.remove('active');
                document.getElementById('content-' + row.dataset.id).classList.remove('active');
            } else {
                found = true;
            }
        }
        empty.hidden = !term || found;
        registry.querySelector('.table-wrapper').hidden = !empty.hidden;
        return matches.size ? institutions : registry;
    }

    search.addEventListener('input', filter);
    search.form.addEventListener('submit', event => {
        event.preventDefault();
        filter().scrollIntoView();
    });
    if (search.value) filter().scrollIntoView();
})();
