// static/js/table_expand.js
(function() {
    function initTableExpand() {
        document.querySelectorAll('.table-row').forEach(row => {
            const id = row.getAttribute('data-id');
            const content = document.getElementById(`content-${id}`);
            if (!content) return;

            const toggle = (e) => {
                if (e.target.closest('a, button, form')) return;
                row.classList.toggle('active');
                content.classList.toggle('active');
            };

            row.addEventListener('click', toggle);
        });
    }

    // Инициализация при загрузке
    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', initTableExpand);
    } else {
        initTableExpand();
    }
})();
