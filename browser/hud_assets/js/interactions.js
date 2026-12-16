(() => {
    // Evita registrar los listeners dos veces en el mismo documento.
    if (window._antigravityInteractionsRegistered) return;
    window._antigravityInteractionsRegistered = true;

    window._registerAntigravityInteractions = (container) => {
        if (!container) return;

        // Los listeners van sobre document, así que basta con registrarlos una sola vez.
        if (window._agListenersAttached) return;
        window._agListenersAttached = true;

        document.addEventListener('mousedown', (e) => {
            const ripple = document.createElement('div');
            ripple.className = 'atlas-click-ripple';
            ripple.style.left = e.clientX + 'px';
            ripple.style.top = e.clientY + 'px';
            container.appendChild(ripple);
            setTimeout(() => ripple.remove(), 600);
        }, true);

        document.addEventListener('input', (e) => {
            if (!e.target || !e.target.getBoundingClientRect) return;
            const rect = e.target.getBoundingClientRect();
            const fx = document.createElement('div');
            fx.className = 'atlas-type-fx';
            const textContent = e.data || (e.target.value ? e.target.value.slice(-1) : '*');
            fx.textContent = textContent;
            fx.style.left = (rect.left + Math.random() * rect.width) + 'px';
            fx.style.top = (rect.top - 15) + 'px';
            container.appendChild(fx);
            setTimeout(() => fx.remove(), 800);
        }, true);

        document.addEventListener('focusin', (e) => {
            if (e.target && e.target.classList) e.target.classList.add('atlas-focus-outline');
        }, true);
        
        document.addEventListener('focusout', (e) => {
            if (e.target && e.target.classList) e.target.classList.remove('atlas-focus-outline');
        }, true);
    };
})();
