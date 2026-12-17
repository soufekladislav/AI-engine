(() => {
    const root = document.querySelector('.fmo-remote');
    if (!root) return;
    let dirty = false, choosing = false;
    const picker = root.querySelector('[data-fmo-picker]');
    if (picker) {
        const form = picker.form;
        const ids = form.elements.attachment_ids;
        const grid = form.querySelector('.fmo-grid');
        const info = form.querySelector('[data-fmo-info]');
        const start = form.querySelector('[value="prepare"]');
        function update() {
            const count = ids.value ? ids.value.split(',').length : 0;
            const many = count > 1;
            const preview = form.elements.mode.value === 'preview';
            form.querySelector('[data-fmo-bulk]').hidden = !many;
            form.elements.auto_apply.required = many;
            start.disabled = !count || (many && preview);
            info.textContent = !count ? 'Vyber až 50 obrázků.' :
                many && preview ? 'Pro náhled vyber jen jeden obrázek.' :
                many ? 'Vybráno ' + count + '. Za každý přijatý obrázek se odečte 1 kredit.' :
                preview ? 'Originál zůstane beze změny.' : 'Před uložením výsledek potvrdíš.';
            start.textContent = many ? '▶ Spustit dávku' : '▶ Spustit za 1 kredit';
        }
        update();
        form.elements.mode.addEventListener('change', update);
        picker.addEventListener('click', () => {
            const frame = wp.media({title:'Vyber obrázky', button:{text:'Použít výběr'},
                library:{type:'image'}, multiple:'add'});
            choosing = true;
            frame.on('close', () => { choosing = false; });
            frame.on('select', () => {
                const files = frame.state().get('selection').toJSON();
                dirty = true;
                grid.replaceChildren();
                ids.value = '';
                form.elements.auto_apply.checked = false;
                if (files.length > 50) {
                    update();
                    info.textContent = 'Výběr je příliš velký. Vyber nejvýše 50 obrázků.';
                    return;
                }
                ids.value = files.map(file => file.id).join(',');
                files.forEach(file => {
                    const image = document.createElement('img');
                    image.src = file.sizes?.thumbnail?.url || file.icon || file.url;
                    image.alt = image.title = file.filename;
                    grid.append(image);
                });
                update();
            });
            frame.open();
        });
    }
    if (!root.querySelector('[data-fmo-poll="1"]')) return;
    root.addEventListener('input', () => { dirty = true; });
    root.addEventListener('submit', event => {
        if (event.submitter?.value !== 'download_preview') dirty = true;
    });
    setInterval(() => {
        if (!dirty && !choosing && !document.hidden && !root.contains(document.activeElement)) location.reload();
    }, 30000);
})();
