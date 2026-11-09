#!/usr/bin/env bash
# Coleta da etapa 4: um processo de executar_llms.py por modelo, em paralelo (ADR-007).
# Retomar = rodar de novo, com a mesma semente; o que já foi concluído é pulado, e o
# modelo que já tem processo rodando é pulado pelo próprio executar_llms.py.
# Uso: coletar_paralelo.sh [SEMENTE] [MODELO...]   (sem MODELO: os 7)
# Logs em logs/coleta_<modelo>.log. Parar tudo: pkill -f executar_llms.py
set -euo pipefail
cd "$(dirname "$0")/.."

SEMENTE="${1:-0}"
shift || true
if [ "$#" -gt 0 ]; then
    MODELOS=("$@")
else
    MODELOS=("GPT-4o mini" "GPT-5.6 Sol" "Claude Haiku 4.5" "Gemini 3.6 Flash"
             "Kimi K2.6" "DeepSeek Flash" "Sabiazinho-4")
fi

mkdir -p logs
for m in "${MODELOS[@]}"; do
    # caffeinate -i impede o Mac de dormir por inatividade enquanto o processo roda.
    nohup caffeinate -i .venv/bin/python scripts/executar_llms.py \
        --modelo "$m" --semente "$SEMENTE" >> "logs/coleta_${m// /_}.log" 2>&1 &
    echo "▶ $m (pid $!)"
done
