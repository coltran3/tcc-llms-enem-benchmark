"""Cores de capa dos cadernos do ENEM.

Lista única compartilhada entre ``download_provas.py`` (que extrai a cor do nome
do arquivo nas URLs de override) e ``parse_provas.py`` (que lê a cor do cabeçalho
do PDF). Centralizada aqui para os dois scripts não divergirem; cada um compila a
própria regex a partir desta tupla (um usa limites de palavra, o outro não).
"""

CORES = ("azul", "amarelo", "branco", "rosa", "cinza", "verde")
