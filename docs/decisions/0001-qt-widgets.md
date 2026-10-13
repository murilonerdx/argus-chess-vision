# ADR 0001 — Qt Widgets estilizado (não QML) no MVP

**Status:** aceito · 2026-10-13

A spec permite QML ou Widgets "se isso permitir um MVP real mais cedo". Widgets + QSS + QPainter
entregaram um tabuleiro interativo, overlay de seleção por monitor e testes `offscreen`/`pytest-qt`
sem a camada extra de bindings QML. Separação UI/core mantida: nenhum módulo fora de `argus.ui`
(e `argus.sandbox.render`, que só usa QtGui/QtSvg) importa Qt Widgets. Migrar páginas para QML no
futuro não afeta o núcleo.
