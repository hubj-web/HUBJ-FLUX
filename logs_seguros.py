# -*- coding: utf-8 -*-
"""Logs sem dado financeiro. Duas proteções que valem para TODO log do processo:
1) traceback: ficam os arquivos e linhas, mas a MENSAGEM da exceção é omitida (erro de banco costuma trazer a linha inteira, com valores);
2) acesso (werkzeug): a query string da URL é omitida (filtros podem conter valores digitados)."""
import logging
import re
import traceback

_original = None
_QUERY = re.compile(r"\?[^\s\"']*")


def texto_traceback_seguro(exc_info):
    tipo, valor, tb = exc_info
    partes, vistos, atual, trechos = [], set(), valor, []
    while atual is not None and id(atual) not in vistos:  # cadeia: causa -> contexto
        vistos.add(id(atual))
        trechos.append(atual)
        atual = atual.__cause__ or (None if atual.__suppress_context__ else atual.__context__)
    for exc in reversed(trechos):
        partes.append("Traceback (mensagem omitida por segurança):\n" + "".join(traceback.format_tb(exc.__traceback__)).rstrip()
                      + f"\n{type(exc).__module__}.{type(exc).__qualname__}: <mensagem omitida>")
    return "\n\nA causa acima levou a:\n\n".join(partes)


def instalar():
    """Idempotente: troca a fábrica de registros de log uma única vez."""
    global _original
    if _original is not None:
        return
    _original = logging.getLogRecordFactory()

    def fabrica(*args, **kw):
        r = _original(*args, **kw)
        if r.exc_info and r.exc_info[1] is not None:
            r.exc_text = texto_traceback_seguro(r.exc_info)
            r.exc_info = None
        if r.name == "werkzeug" and isinstance(r.args, tuple):
            r.args = tuple(_QUERY.sub("?[omitido]", a) if isinstance(a, str) else a for a in r.args)
        return r
    logging.setLogRecordFactory(fabrica)
