// Sources page (reader_sources.html): the search box filters as you type, and
// pinning or unpinning updates the lists and the menu without reloading, so a
// reader keeps their place in a long list. Without scripts the form still
// reloads with ?q= and the pin buttons still post.
(function () {
    var form = document.getElementById('source-search');
    var live = document.getElementById('source-live');
    if (!form || !live || !window.fetch || !window.DOMParser) return;
    var input = document.getElementById('source-query');
    var clear = form.querySelector('.source-clear');
    var timer = null;
    var latest = 0;

    function swap(doc) {
        ['source-live', 'source-flashes', 'source-count', 'nav-pinned'].forEach(function (id) {
            var fresh = doc.getElementById(id);
            var old = document.getElementById(id);
            if (fresh && old) old.innerHTML = fresh.innerHTML;
        });
    }

    function load(request) {
        var ticket = ++latest;
        return request.then(function (response) {
            return response.text();
        }).then(function (html) {
            if (ticket !== latest) return;  // a newer keystroke already asked
            swap(new DOMParser().parseFromString(html, 'text/html'));
        }).catch(function () {});
    }

    function search() {
        var q = input.value.trim();
        if (clear) clear.hidden = !q;
        var url = form.action + (q ? '?q=' + encodeURIComponent(q) : '');
        history.replaceState(null, '', url);
        return load(fetch(url, { credentials: 'same-origin' }));
    }

    input.addEventListener('input', function () {
        clearTimeout(timer);
        timer = setTimeout(search, 150);
    });
    form.addEventListener('submit', function (event) {
        event.preventDefault();
        clearTimeout(timer);
        search();
    });
    if (clear) {
        clear.addEventListener('click', function (event) {
            event.preventDefault();
            input.value = '';
            search();
            input.focus();
        });
    }

    live.addEventListener('submit', function (event) {
        var pin = event.target.closest ? event.target.closest('.source-pin') : null;
        if (!pin) return;
        event.preventDefault();
        // The post redirects back to this page, so the reply is the fresh page.
        load(fetch(pin.action, { method: 'POST', body: new FormData(pin), credentials: 'same-origin' }));
    });
})();
