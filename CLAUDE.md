# Estándares de Atlas

DEBE, NO DEBE, DEBERÍA y PUEDE se leen como en RFC 2119.

## Comentarios

- Un comentario DEBE existir solo cuando el código necesita una aclaración.
- NO DEBE narrar lo que hace el código ni contar su historia: sin fechas, sin parches, sin nombres.
- DEBERÍA decir el porqué o avisar de una trampa, en una o dos líneas.
- Cada módulo DEBE abrir con un docstring de una línea que diga qué es.
- Un docstring DEBERÍA caber en una línea. PUEDE crecer para un contrato que la firma no muestra.

## Commits

- El asunto DEBE ir en imperativo: «Añade», «Corrige», «Quita».
- El cuerpo PUEDE existir solo para un dato que el diff no puede mostrar.

## Código

- NO DEBE haber secretos en el código: se leen del `.env`.
- Los finales de línea de un fichero NO DEBEN cambiar.
- Antes de tocar un comentario o un docstring, DEBERÍA buscarse su texto en `modulos/whatsapp/pruebas/`: algunos bancos lo leen.
- Todo cambio DEBERÍA pasar los bancos: `python -m modulos.whatsapp.pruebas.todos`.

## Texto

- Oraciones cortas. En español.
