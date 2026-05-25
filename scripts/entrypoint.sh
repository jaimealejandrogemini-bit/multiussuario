#!/bin/sh
# Entrypoint del contenedor de la app.
# Despacha subcomandos sencillos. Si no se pasa nada, arranca la app.
set -eu

case "${1:-run}" in
  pull-model)
    exec /app/scripts/pull_model.sh
    ;;
  run|"")
    exec python -m src.main
    ;;
  healthcheck)
    # Importa modulos backend criticos. Excluye src.main porque arrastra
    # FreeSimpleGUI/tkinter, que requiere libtk en runtime y solo importa
    # cuando hay servidor grafico. La GUI se valida fuera del healthcheck.
    exec python -c "import src.db, src.llm, src.monitor, src.tickets, src.auth, src.bridge, src.backup, src.models"
    ;;
  *)
    # Permite ejecutar comandos arbitrarios: `docker compose run app python -m pytest`
    exec "$@"
    ;;
esac
