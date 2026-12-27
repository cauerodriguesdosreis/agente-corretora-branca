"""Ferramentas que a IA pode chamar: consultas às planilhas da corretora (app/fonte_dados.py),
o pedido de passagem para a corretora e a ficha do lead (registrar_lead).

Sem banco: leem os dados já validados, das planilhas ou dos CSVs, e
devolvem só o que pode chegar ao lead. A IA não inventa região, documento
nem horário; pergunta aqui.

executar(nome, argumentos_json) é a única porta de entrada usada pelo
agente: nunca levanta exceção. Nome desconhecido ou argumento inválido vira
{"erro": ...}, que volta para a IA como resultado da ferramenta, em vez de
derrubar o atendimento.
"""

import json
import re
import unicodedata
from collections.abc import Iterable, Sequence
from datetime import date, datetime, timedelta
from typing import Any

from app.escolha import (
    HORARIOS_OFERECIDOS,
    HORARIOS_POR_PERIODO,
    NOMES_DIAS,
    EscolhaDaVisita,
    dias_citados,
    ler_escolha,
    nome_do_dia,
    periodo_do_horario,
)
from app.fonte_dados import DIAS_SEMANA, LINHAS_DA_COMPOSICAO, TIPOS_RENDA, Dados, carregar_dados, separar_locais
from app.guardrails import SAO_PAULO
from app.privacidade import remover_cpf

COMPOSICOES_RENDA = ("individual", "composta")
PERIODOS = ("manha", "tarde", "noite")
_COLUNA_PERIODO = {"manha": "horario_manha", "tarde": "horario_tarde", "noite": "horario_noite"}
# Locais que o agente oferece primeiro: os primeiros de local_plantao. Quem
# define a prioridade é a ordem da planilha, nunca um nome no código.
LOCAIS_PRIORITARIOS = 2
# Datas sem plantão mesmo caindo em dia ativo (dia/mês).
FERIADOS = ((12, 25), (1, 1))
# Vésperas de Natal e Ano Novo: a corretora atende de manhã e à tarde, não à noite.
VESPERAS = ((12, 24), (12, 31))
# Período que a corretora só faz combinando direto: o agente não oferece.
_SO_COMBINANDO = "apenas combinando"
# Três semanas: 25/12 e 01/01 caem no mesmo dia da semana, então pedir
# esse dia logo antes do Natal pula duas semanas seguidas.
_DIAS_DE_BUSCA = 21

# "ambos" na planilha quer dizer que há unidades com e sem. Traduzido aqui
# para a IA não ler como "todas têm" (o prompt proíbe dizer isso).
_ALGUMAS_UNIDADES = "em algumas unidades"
# Palavras que não ajudam a achar a região: "Avenida Giovanni Gronchi" e
# "Av. Giovanni Gronchi" casam.
_PALAVRAS_VAZIAS = frozenset({"av", "avenida"})
# Termo curto demais ("a", "sp") casaria com tudo.
_MENOR_TERMO = 3


def agora() -> datetime:
    """Relógio das ferramentas e da data no prompt; os testes trocam por monkeypatch.

    Não é argumento das funções: a IA poderia mandar um "agora" inventado.
    """
    return datetime.now(SAO_PAULO)


def _normalizar(texto: str) -> str:
    """Minúsculas e sem acento: "Sábado", "sabado" e "SÁBADO" casam."""
    sem_acento = unicodedata.normalize("NFKD", texto).encode("ascii", "ignore").decode()
    return sem_acento.strip().lower()


def _chave_de_busca(texto: str) -> str:
    palavras = re.sub(r"[^a-z0-9]+", " ", _normalizar(texto)).split()
    return " ".join(p for p in palavras if p not in _PALAVRAS_VAZIAS)


def _sim(valor: str) -> bool:
    return _normalizar(valor) == "sim"


def _texto_opcional(nome: str, valor: Any) -> str | None:
    if valor is None:
        return None
    if not isinstance(valor, str):
        raise ValueError(f"{nome} deve ser texto")
    return valor.strip() or None


# --- regiões -------------------------------------------------------------------


def consultar_regioes(regiao: str | None = None, zona_sp: str | None = None) -> dict[str, Any]:
    """Regiões com lançamento ativo que casam com o que o lead falou.

    regiao e zona_sp valem o mesmo: cada termo é procurado no nome da região
    e na zona, sem acento e por trecho ("giovanni gronchi", "sul"). A IA às
    vezes manda o bairro em zona_sp; assim funciona igual. Termo que não casa
    com nada é ignorado se outro casou (regiao="Interlagos", zona_sp="Zona
    Leste" ainda acha Interlagos).

    Nunca devolve lista vazia: sem nada encontrado, "encontrou" é false e
    vêm todas as regiões com lançamento, para a IA dizer onde há.
    """
    termos = [t for t in (_texto_opcional("regiao", regiao), _texto_opcional("zona_sp", zona_sp)) if t]
    ativas = [linha for linha in carregar_dados()["regioes.csv"] if _sim(linha["lancamento_ativo"])]
    if not termos:
        return {"encontrou": True, "regioes": [_regiao_publica(l) for l in ativas]}

    achadas = None
    for termo in termos:
        casam = [l for l in ativas if _casa(termo, l)]
        if casam:
            achadas = casam if achadas is None else [l for l in achadas if l in casam] or achadas
    if not achadas:
        return {"encontrou": False, "regioes_com_lancamento": [_regiao_publica(l) for l in ativas]}
    return {"encontrou": True, "regioes": [_regiao_publica(l) for l in achadas]}


def _casa(termo: str, linha: dict[str, str]) -> bool:
    chave = _chave_de_busca(termo)
    if len(chave) < _MENOR_TERMO:
        return False
    for campo in (linha["regiao"], linha["zona_sp"]):
        valor = _chave_de_busca(campo)
        # Nos dois sentidos: "sul" está em "zona sul", e "interlagos" está em
        # "perto de interlagos".
        if valor and (chave in valor or valor in chave):
            return True
    return False


def _regiao_publica(linha: dict[str, str]) -> dict[str, str]:
    # Lista de campos permitidos, não de proibidos: observacao_interna é
    # anotação da corretora e nunca sai, nem se a planilha ganhar coluna.
    publica = {
        "regiao": linha["regiao"],
        "zona_sp": linha["zona_sp"],
        "dormitorios_disponiveis": linha["dormitorios_disponiveis"],
        "varanda": _caracteristica(linha["varanda"]),
        "vaga_de_garagem": _caracteristica(linha["vaga_de_garagem"]),
    }
    if linha["referencia_publica"]:
        publica["referencia_publica"] = linha["referencia_publica"]
    return publica


def _caracteristica(valor: str) -> str:
    return _ALGUMAS_UNIDADES if _normalizar(valor) == "ambos" else valor


# --- documentos ----------------------------------------------------------------


def consultar_documentos(
    tipo_renda: str, composicao_renda: str | None = None, tipo_renda_outra_pessoa: str | None = None
) -> dict[str, Any]:
    """Documentos para a análise de crédito, por tipo de renda, já como texto pronto.

    Um documento por linha, na ordem da planilha: a IA mandava a lista
    resumida, reordenada ou com itens juntos. Observação vai na mesma linha
    ("Extrato do FGTS, se possuir"). As certidões de casado e de divorciado
    valem para todo comprador. Com composicao_renda composta, a mesma lista
    termina avisando que os documentos são de cada pessoa.

    tipo_renda_outra_pessoa é o tipo de quem junta renda com o lead (casal
    com um CLT e um autônomo) e já faz a composição ser composta. Os
    documentos dela entram depois dos do lead, e o que se repete (RG,
    endereço, e-mail, certidões) sai uma vez só: aqui, e não no prompt,
    para a IA não juntar nem cortar itens.
    """
    tipo = _tipo_de_renda("tipo_renda", tipo_renda)
    outro = _tipo_de_renda("tipo_renda_outra_pessoa", tipo_renda_outra_pessoa) if tipo_renda_outra_pessoa else None
    composicao = _normalizar(_texto_opcional("composicao_renda", composicao_renda) or COMPOSICOES_RENDA[0])
    if composicao not in COMPOSICOES_RENDA:
        raise ValueError(f"composicao_renda deve ser um de: {', '.join(COMPOSICOES_RENDA)}")
    composta = composicao == "composta" or outro is not None
    partes = [tipo, *([outro] if outro and outro != tipo else []), *([LINHAS_DA_COMPOSICAO] if composta else [])]
    vistos: set[str] = set()
    linhas = []
    for parte in partes:
        for linha in carregar_dados()["documentos.csv"]:
            chave = _normalizar(linha["documento"])
            if linha["tipo_renda"] == parte and chave not in vistos:
                vistos.add(chave)
                linhas.append(_linha_de_documento(linha["documento"], linha["observacao"]))
    resultado = {"tipo_renda": tipo, "lista": "\n".join(linhas)}
    if outro is not None:
        resultado["tipo_renda_outra_pessoa"] = outro
    return resultado


def _tipo_de_renda(nome: str, valor: Any) -> str:
    bruto = _texto_opcional(nome, valor)
    tipo = next((t for t in TIPOS_RENDA if bruto and _normalizar(t) == _normalizar(bruto)), None)
    if tipo is None:
        raise ValueError(f"{nome} deve ser um de: {', '.join(TIPOS_RENDA)}")
    return tipo


def linhas_de_documentos() -> list[str]:
    """Todas as linhas de documento da planilha, como a ferramenta escreve, sem repetir.

    Para o agente reescrever um item que a IA mandou com parêntese
    ("Extrato do FGTS (se possuir)") sem perder o conteúdo.
    """
    linhas: list[str] = []
    for linha in carregar_dados()["documentos.csv"]:
        texto = _linha_de_documento(linha["documento"], linha["observacao"])
        if texto not in linhas:
            linhas.append(texto)
    return linhas


def parenteses_dos_enderecos() -> set[str]:
    """Trechos entre parênteses dos endereços do plantão ("(Santo Amaro)").

    Fazem parte do endereço: o agente não os tira da resposta, nem quando o
    endereço veio do histórico, sem consulta no turno.
    """
    return {
        trecho
        for linha in carregar_dados()["enderecos_plantao.csv"]
        for trecho in re.findall(r"\([^()]*\)", linha["endereco"])
    }


def _linha_de_documento(documento: str, observacao: str) -> str:
    if not observacao:
        return documento
    return f"{documento}, {observacao[0].lower()}{observacao[1:]}"


# --- horários do plantão -------------------------------------------------------


SEM_ESCOLHA = EscolhaDaVisita()
_SEM_PLANTAO = {"encontrou": False, "motivo": "sem plantão nesse dia e período; só combinando com a Corretora Branca"}


def escolha_da_visita(falas: Iterable[tuple[str, str | None]], novas: Sequence[str | None]) -> EscolhaDaVisita:
    """O que o lead já escolheu da visita, pela conversa inteira (app/escolha.py)."""
    dados = carregar_dados()
    enderecos = {linha["local"]: linha["endereco"] for linha in dados["enderecos_plantao.csv"]}
    return ler_escolha(falas, novas, {local: enderecos[local] for local in _todos_os_locais(dados)}, _hoje())


def recusou_os_prioritarios(visita: EscolhaDaVisita) -> bool:
    prioritarios = _todos_os_locais(carregar_dados())[:LOCAIS_PRIORITARIOS]
    return bool(prioritarios) and set(prioritarios) <= visita.recusados


def consultar_horarios_plantao(
    periodo: str, dia_semana: str | None = None, *, visita: EscolhaDaVisita = SEM_ESCOLHA
) -> dict[str, Any]:
    """Só o que a etapa da visita precisa: dia e horários, ou os plantões, nunca os dois.

    A IA recebia tudo e mandava tudo junto. Quem decide a etapa é o código,
    por visita (não é argumento da IA), e proximo_passo diz a ela o que
    perguntar. O dia também é do código: o primeiro com plantão a partir de
    amanhã (a IA oferecia dia já passado ou domingo) ou, depois de
    oferecido, o mesmo até o lead pedir outro.
    """
    chave_periodo = _normalizar(_texto_opcional("periodo", periodo) or "")
    if chave_periodo not in PERIODOS:
        raise ValueError(f"periodo deve ser um de: {', '.join(PERIODOS)}")
    indice_dia = _indice_do_dia(_texto_opcional("dia_semana", dia_semana))

    # Uma leitura só: agenda e endereços têm que ser da mesma versão.
    dados = carregar_dados()
    if visita.horario is None and (
        visita.onde_fica or visita.citado or (visita.local is None and recusou_os_prioritarios(visita))
    ):
        # O lead quer saber do lugar: sem dia nem horário.
        return {"encontrou": True, **_etapa_do_local(_todos_os_locais(dados), dados, visita)}

    if visita.horario is not None:
        chave_periodo = periodo_do_horario(visita.horario)
    oferecido = visita.dias[0] if len(visita.dias) == 1 else None
    if visita.horario is not None and oferecido and indice_dia in (None, oferecido.weekday()):
        dia = oferecido
    else:
        dia = _proximo_dia(dados, chave_periodo, indice_dia, visita.local)
    linha = _linha_da_agenda(dados, dia) if dia else None
    if dia is None or linha is None:
        return dict(_SEM_PLANTAO)
    if visita.horario is None:
        depois = f"; o plantão já é o de {visita.local}, não pergunte de novo" if visita.local else ""
        return {
            "encontrou": True,
            "dia": nome_do_dia(dia),
            "horarios": list(HORARIOS_POR_PERIODO[chave_periodo]),
            "proximo_passo": "diga o dia e os dois horários e pergunte só qual horário fica melhor; "
            f"não fale de plantão nem de endereço{depois}",
        }
    etapa = {"encontrou": True, "dia": nome_do_dia(dia), "horario": visita.horario}
    if visita.local is None:
        return {**etapa, **_etapa_do_local(separar_locais(linha["local_plantao"]), dados, visita)}
    etapa["local"] = visita.local
    if dia in visita.dias:
        etapa["proximo_passo"] = "o lead já escolheu tudo: chame passar_para_corretora com visita_escolhida"
    else:
        etapa["proximo_passo"] = "diga o dia, o horário e o plantão e pergunte só se pode ser nesse dia"
    return etapa


def _etapa_do_local(locais: list[str], dados: Dados, visita: EscolhaDaVisita) -> dict[str, Any]:
    """Os plantões desta vez, com o endereço, para o lead saber aonde ir antes de escolher.

    Os que não são prioritários só servem se o lead recusar os prioritários
    ou pedir um pelo nome (regra da corretora).
    """
    pedido = visita.citado or visita.local
    if pedido:
        return {
            "plantao_pedido": _com_endereco([pedido], dados),
            "proximo_passo": "diga o endereço desse plantão, sem oferecer outro, e "
            + (_depois_do_endereco(visita) if visita.local == pedido else "pergunte só se pode ser nele"),
        }
    prioritarios = [l for l in locais[:LOCAIS_PRIORITARIOS] if l not in visita.recusados]
    if prioritarios:
        so_endereco = visita.onde_fica and visita.horario is None
        return {
            "locais_prioritarios": _com_endereco(prioritarios, dados),
            "proximo_passo": "diga esses plantões com o endereço, sem horário, e pergunte só qual fica melhor"
            if so_endereco
            else "confirme o dia e o horário, ofereça esses plantões com o endereço e pergunte só qual fica melhor",
        }
    outros = [l for l in locais[LOCAIS_PRIORITARIOS:] if l not in visita.recusados]
    if outros:
        return {
            "outros_locais": _com_endereco(outros, dados),
            "proximo_passo": "reconheça em poucas palavras, ofereça esses plantões com o endereço "
            "e pergunte só qual fica melhor",
        }
    return {
        "proximo_passo": "ele recusou todos os plantões: pergunte só qual região fica melhor pra ele e, quando "
        "disser, chame passar_para_corretora com sem_horario e a região em preferencia"
    }


def _depois_do_endereco(visita: EscolhaDaVisita) -> str:
    if visita.horarios_oferecidos:
        return f"pergunte só qual horário fica melhor: {' ou '.join(visita.horarios_oferecidos)}"
    return "pergunte só se prefere manhã, tarde ou noite, se ele ainda não disse"


def _hoje() -> date:
    return agora().astimezone(SAO_PAULO).date()


def _linha_da_agenda(dados: Dados, dia: date) -> dict[str, str] | None:
    return next((l for l in dados["agenda_plantao.csv"] if l["dia_semana"] == DIAS_SEMANA[dia.weekday()]), None)


def _proximo_dia(dados: Dados, periodo: str, indice_dia: int | None, local: str | None) -> date | None:
    """Primeiro dia com plantão no período, a partir de amanhã; com local, só dia em que ele atende.

    Pula domingo, 25/12, 01/01, a noite de 24/12 e 31/12, dia inativo e
    período "Apenas combinando".
    """
    for desloc in range(1, _DIAS_DE_BUSCA + 1):
        dia = _hoje() + timedelta(days=desloc)
        if indice_dia is not None and dia.weekday() != indice_dia:
            continue
        linha = _linha_da_agenda(dados, dia)
        if _tem_plantao(dia, linha, periodo) and (local is None or local in separar_locais(linha["local_plantao"])):
            return dia
    return None


def _indice_do_dia(bruto: str | None) -> int | None:
    if not bruto:
        return None
    # "segunda-feira" e "segunda" valem o mesmo.
    chave = _normalizar(bruto).removesuffix("-feira").removesuffix(" feira")
    indice = next((i for i, d in enumerate(DIAS_SEMANA) if _normalizar(d) == chave), None)
    if indice is None:
        raise ValueError(f"dia_semana deve ser um de: {', '.join(DIAS_SEMANA)}")
    return indice


def _tem_plantao(dia: date, linha: dict[str, str] | None, periodo: str) -> bool:
    if linha is None or not _sim(linha["ativo"]):
        return False
    # Domingo fica fora mesmo se a planilha mudar: a corretora não faz plantão.
    if dia.weekday() == 6 or (dia.month, dia.day) in FERIADOS:
        return False
    if periodo == "noite" and (dia.month, dia.day) in VESPERAS:
        return False
    janela = linha[_COLUNA_PERIODO[periodo]]
    return bool(janela) and _SO_COMBINANDO not in _normalizar(janela)


def _com_endereco(locais: list[str], dados: Dados) -> list[dict[str, str]]:
    enderecos = {linha["local"]: linha["endereco"] for linha in dados["enderecos_plantao.csv"]}
    return [{"local": local, "endereco": enderecos[local]} for local in locais]


# --- passagem para a corretora --------------------------------------------------

# Motivos que só a IA percebe; os outros (nome sujo, pedido de humano...) o
# código pega antes dela, em guardrails.check_inbound.
MOTIVOS_PASSAGEM = ("visita_escolhida", "insistiu_em_valor", "irritado", "sem_horario")
VISITA = "visita_escolhida"
SEM_HORARIO = "sem_horario"
# A preferência vai para a ponte que o lead lê: curta e numa linha só, para
# a IA não usar o campo para escrever uma resposta inteira.
MAX_PREFERENCIA = 60


def passar_para_corretora(
    motivo: str,
    dia: str | None = None,
    horario: str | None = None,
    local: str | None = None,
    preferencia: str | None = None,
    *,
    visita: EscolhaDaVisita = SEM_ESCOLHA,
) -> dict[str, Any]:
    """Confere o pedido de passagem; quem passa a conversa e manda a ponte é o agente.

    Na visita, dia, horário e local vão para a mensagem-ponte que o lead lê,
    e a IA já passou um plantão que ele nunca escolheu: só valem o horário e
    o local que o lead escolheu e um dia que o agente ofereceu (visita, lida
    da conversa pelo código). Faltando ou diferente, o erro diz o que
    perguntar. O que a IA deixou de mandar e já está escolhido, o código põe.

    Em sem_horario, a preferência do lead (dia e horário, ou a região, se
    ele recusou todos os locais) é obrigatória: a corretora acerta o horário com ela, e o lead
    lê na ponte que foi anotada. Sem ela, o erro manda a IA perguntar.
    """
    chave = _normalizar(_texto_opcional("motivo", motivo) or "")
    if chave not in MOTIVOS_PASSAGEM:
        raise ValueError(f"motivo deve ser um de: {', '.join(MOTIVOS_PASSAGEM)}")
    if chave == SEM_HORARIO:
        return {"passagem": chave, "preferencia": _preferencia(preferencia)}
    if chave != VISITA:
        return {"passagem": chave}

    return {"passagem": VISITA, **_visita_conferida(visita, dia, horario, local)}


def _visita_conferida(visita: EscolhaDaVisita, dia: Any, horario: Any, local: Any) -> dict[str, str]:
    dia_dito = _texto_opcional("dia", dia)
    horario_dito = _texto_opcional("horario", horario)
    local_dito = _texto_opcional("local", local)
    if visita.horario is None:
        opcoes = f": {' ou '.join(visita.horarios_oferecidos)}" if visita.horarios_oferecidos else ""
        consulte = "" if opcoes else "; se ainda não ofereceu, chame consultar_horarios_plantao"
        raise ValueError(f"o lead ainda não escolheu o horário: pergunte só qual horário fica melhor{opcoes}{consulte}")
    if visita.local is None:
        raise ValueError(
            "o lead ainda não escolheu o plantão: não escolha por ele; chame consultar_horarios_plantao "
            "e pergunte só qual plantão fica melhor"
        )
    if not visita.dias:
        raise ValueError(
            "o dia ainda não foi dito ao lead, ou já passou: chame consultar_horarios_plantao, diga o dia "
            "e pergunte só se pode ser nesse dia"
        )
    if horario_dito and not _mesmo_horario(horario_dito, visita.horario):
        raise ValueError(f"o horário que o lead escolheu é {visita.horario}: chame de novo com ele")
    if local_dito and _chave_de_busca(local_dito) != _chave_de_busca(visita.local):
        raise ValueError(f"o plantão que o lead escolheu é {visita.local}: chame de novo com ele")
    oferecidos = " ou ".join(nome_do_dia(d) for d in visita.dias)
    ditos = [d for d in dias_citados(dia_dito, _hoje()) if d in visita.dias] if dia_dito else list(visita.dias)
    if not ditos:
        raise ValueError(f"o dia tem que ser um que você ofereceu: {oferecidos}")
    if len(ditos) > 1:
        raise ValueError(f"falta o dia: pergunte só qual dia fica melhor, {oferecidos}")
    dados = carregar_dados()
    linha = _linha_da_agenda(dados, ditos[0])
    if not _tem_plantao(ditos[0], linha, periodo_do_horario(visita.horario)) or (
        visita.local not in separar_locais(linha["local_plantao"])
    ):
        raise ValueError(
            "não há esse plantão nesse dia e horário: chame consultar_horarios_plantao e ofereça o que ela devolver"
        )
    return {"dia": nome_do_dia(ditos[0]), "horario": visita.horario, "local": visita.local}


def _mesmo_horario(dito: str, escolhido: str) -> bool:
    # "11H", "11:00" e "11h00" são o mesmo horário.
    def chave(texto: str) -> str:
        return re.sub(r"[^0-9h]", "", _normalizar(texto).replace(":", "h")).removesuffix("00").rstrip("h")

    return chave(dito) == chave(escolhido)


INSISTIU_EM_VALOR = "insistiu_em_valor"
# Pergunta de valor do lead, sem acento: preço, valor, parcela, entrada ou
# "quanto custa/fica/é/sai". "quanto ganha" não conta.
_PERGUNTA_DE_VALOR = re.compile(
    r"\b(precos?|valor(es)?|parcelas?|entrada)\b|\bquanto( que)? (custa|custam|fica|ficam|e|sai|saem)\b"
)
# Recusa explícita dos caminhos (análise, documentos, visita). "só quero
# saber o preço" sozinho é insistência, não recusa: espera a 3ª pergunta.
_RECUSA_DOS_CAMINHOS = re.compile(
    r"\bnada disso\b|\bdispenso\b"
    r"|\bnao (quero|preciso|vou) (fazer |mandar |marcar |agendar )?(a |o |os |as |uma |um |nenhuma? )?"
    r"(analise|visita|documentos?|lista|plantao)\b"
)
# Passo da seção Valor do sistema.md para cada pergunta antes da 3ª.
_PASSO_DO_VALOR = {
    1: "responda pelo passo 1 da seção Valor: depende do que a Caixa aprovar para o perfil dele, "
    "por isso o primeiro passo é a análise; ofereça os dois caminhos",
    2: "responda pelo passo 2 da seção Valor: reconheça e ofereça algo concreto, "
    "a lista de documentos ou dois horários de visita",
}


def pergunta_de_valor(texto: str | None) -> bool:
    """A mensagem do lead pergunta preço, valor, parcela, entrada ou quanto custa/fica/é."""
    return bool(texto) and _PERGUNTA_DE_VALOR.search(_texto_de_busca(texto)) is not None


def _texto_de_busca(texto: str) -> str:
    return " ".join(_normalizar(texto).split())


def erro_de_insistencia(do_lead: Sequence[str | None], novas: Sequence[str | None]) -> str | None:
    """Por que insistiu_em_valor ainda não vale; None se vale.

    A IA passava já na primeira pergunta de valor. Conta as mensagens do
    lead que perguntam valor (do_lead: histórico e novas, em ordem); vale
    a partir da 3ª, ou na 2ª se uma das novas recusa os caminhos.
    """
    perguntas = sum(1 for texto in do_lead if pergunta_de_valor(texto))
    if perguntas >= 3:
        return None
    recusou = any(texto and _RECUSA_DOS_CAMINHOS.search(_texto_de_busca(texto)) for texto in novas)
    if perguntas == 2 and recusou:
        return None
    if perguntas == 0:
        return "o lead não perguntou valor: não passe por insistiu_em_valor; siga o roteiro"
    return (
        f"esta é a {perguntas}ª pergunta de valor do lead: não passe por insistiu_em_valor "
        f"(só na 3ª, ou na 2ª se ele recusar os caminhos); {_PASSO_DO_VALOR[perguntas]}"
    )


# --- trava do período -----------------------------------------------------------

CONSULTAR_HORARIOS = "consultar_horarios_plantao"
ERRO_SEM_PERIODO = "o lead ainda não disse o período: pergunte se prefere manhã, tarde ou noite"

# Sai do texto antes da busca: cumprimento, "ontem à noite", "mais tarde" e
# duração ("retorno em 2 horas", "8 horas por dia") não dizem quando ele pode ir.
_NAO_E_PERIODO = re.compile(
    r"\b(bo[am]|otim[ao]) (dia|tarde|noite)\b"
    r"|\b(ante)?ontem (a|de|pela) (manha|tarde|noite)\b"
    r"|\bmais tarde\b|\btarde demais\b"
    r"|\b(ha|faz|em|daqui( a)?|dura|demora|leva) (ate |umas |uns )?\d{1,3} ?(h|hs|hrs|horas?)\b"
    r"|\b\d{1,3} ?(h|hs|hrs|horas?) (por|ao|de|atras)\b(?! (manha|tarde|noite))"
)
_HORA = r"([01]?\d|2[0-3])"
_PERIODO_DO_LEAD = re.compile(
    r"\b(manha|manhazinha|tarde|tardinha|noite|noitinha)\b"
    rf"|\b{_HORA} ?(h|hs|hrs|horas?)( ?[0-5]\d)?\b|\b{_HORA}:[0-5]\d\b"
    rf"|\b(depois|antes|a partir|por volta) das {_HORA}\b|\bas {_HORA}(?= ?([.,!?]|$))"
    r"|\bmeio[- ]dia\b|\b(no|do) almoco\b|\b(fim|final) d[eo] (dia|expediente)\b"
    r"|\b(depois|antes|saio|sair|saindo) d[oe] (meu )?(trabalho|servico|expediente)\b"
    r"|\bapos o (trabalho|servico|expediente)\b"
    r"|\b(logo|bem) cedo\b|\bcedinho\b|\bqualquer (horario|hora|periodo)\b"
)
# "Comprovante de endereço" é documento, e "meu endereço" é o do lead.
_OUTRO_ENDERECO = re.compile(r"\bcomprovante (de|do) enderecos?\b|\bmeu endereco\b")
# "Onde fica?" sozinho ou do plantão; "onde fica o apartamento?" é outra pergunta.
_ONDE_FICA_O_PLANTAO = re.compile(
    r"\benderecos?\b"
    r"|\b(onde|aonde) (que )?(fica|ficam|e|sao|seria)( (isso|ai|mesmo))?( ?[?.!,]| (e|pra|para)\b|$)"
    r"|\b(onde|aonde) (que )?(fica|ficam|e|sao|seria) (o |os |esse |esses |essa |a )?(plantao|plantoes|stand|visita)\b"
    r"|\b(plantao|plantoes|stand) (fica|ficam|e) (onde|aonde)\b|\bonde (voces|vcs) ficam\b"
    r"|\b(onde|aonde) (que )?(eu )?(posso|devo|tenho que|preciso) (ir|visitar)\b"
    r"|\bcomo (que )?(eu )?(chego|faco p(a)?ra chegar)\b"
    r"|\b(me|qual|manda|mandar|passa|passar|envia|enviar)( \w+){0,2} localizacao\b"
)
_PERIODO = re.compile(r"\b(manha|tarde|noite)\b")
_PEDE_ESCOLHA = re.compile(r"\b(qual|prefere|melhor)\b")
_PERGUNTA = re.compile(r"[^.!?]+\?")


def fala_de_periodo(texto: str | None) -> bool:
    """O lead disse um período ou horário ("de manhã", "19h", "depois do trabalho")."""
    return bool(texto) and _PERIODO_DO_LEAD.search(_NAO_E_PERIODO.sub(" ", _texto_de_busca(texto))) is not None


def pergunta_onde_fica(texto: str | None) -> bool:
    """O lead perguntou onde fica o plantão ou pediu o endereço."""
    return bool(texto) and _ONDE_FICA_O_PLANTAO.search(_OUTRO_ENDERECO.sub(" ", _texto_de_busca(texto))) is not None


def pergunta_o_periodo(balao: str | None) -> bool:
    """O balão do agente pergunta manhã, tarde ou noite, com essas palavras ou com "período"."""
    texto = _NAO_E_PERIODO.sub(" ", _texto_de_busca(balao or ""))
    perguntas = " ".join(_PERGUNTA.findall(texto))
    if not perguntas:
        return False
    if re.search(r"\bperiodo\b", perguntas):
        return True
    # "Temos de manhã, à tarde e à noite. Qual prefere?" também pergunta.
    return len(set(_PERIODO.findall(texto))) >= 2 and bool(
        _PERIODO.search(perguntas) or _PEDE_ESCOLHA.search(perguntas)
    )


def ofereceu_horarios(texto: str | None) -> bool:
    """O agente já ofereceu os dois horários de um período ("às 9h ou às 11h")."""
    busca = _texto_de_busca(texto or "")
    return any(all(re.search(rf"\b{h}\b", busca) for h in horarios) for horarios in HORARIOS_POR_PERIODO.values())


def ofereceu_algum_horario(texto: str | None) -> bool:
    """A mensagem cita um dos horários de visita, mesmo sozinho ("às 11h")."""
    busca = _texto_de_busca(texto or "")
    return any(re.search(rf"\b{horario}\b", busca) for horario in HORARIOS_OFERECIDOS)


def erro_de_periodo(
    do_lead: Sequence[str | None],
    novas: Sequence[str | None],
    do_agente: Sequence[str | None],
    ultima_fala: Sequence[str | None],
) -> str | None:
    """Por que consultar_horarios_plantao ainda não vale; None se vale.

    A IA inventava o período e oferecia horário e local a quem só disse
    "prefiro visitar primeiro". do_lead e do_agente são a conversa inteira;
    ultima_fala, os balões do agente logo antes das novas. Depois da pergunta
    do período vale qualquer resposta, para "tanto faz" não virar laço; e
    depois dos horários oferecidos também, para "o primeiro" poder consultar
    os locais de novo.
    """
    if any(fala_de_periodo(t) for t in do_lead) or any(pergunta_onde_fica(t) for t in novas):
        return None
    if any(pergunta_o_periodo(t) for t in ultima_fala) or any(ofereceu_horarios(t) for t in do_agente):
        return None
    return ERRO_SEM_PERIODO


def _preferencia(valor: Any) -> str:
    texto = " ".join((_texto_opcional("preferencia", valor) or "").split())
    if not texto:
        raise ValueError(
            "para sem_horario falta preferencia: pergunte ao lead qual dia e horário ficam melhor pra ele "
            "(ou qual região, se ele recusou todos os locais)"
        )
    if len(texto) > MAX_PREFERENCIA or any(c in texto for c in "{}"):
        raise ValueError(
            f"preferencia deve ser curta (até {MAX_PREFERENCIA} letras), só o dia, o horário ou a região "
            "que o lead disse. Ex.: sábado de manhã"
        )
    # Sem ponto no fim: a ponte continua a frase depois dela.
    return texto.rstrip(".!")


def _todos_os_locais(dados: Dados) -> list[str]:
    """Plantões da agenda, sem repetir, na ordem da planilha (que é a prioridade)."""
    locais: list[str] = []
    for linha in dados["agenda_plantao.csv"]:
        locais.extend(l for l in separar_locais(linha["local_plantao"]) if l not in locais)
    return locais


def pedido_de_passagem(nome: str, resultado_json: str) -> dict[str, str] | None:
    """O pedido de passagem já conferido, se a chamada foi passar_para_corretora sem erro."""
    if nome != "passar_para_corretora":
        return None
    resultado = json.loads(resultado_json)
    return resultado if "passagem" in resultado else None


# --- dados do lead -----------------------------------------------------------------

REGISTRAR_LEAD = "registrar_lead"
# Respostas dos passos 1, 3 e 4 do roteiro (app/prompts/sistema.md). Lista
# fechada: a corretora filtra por elas, e texto livre viraria dez grafias.
ESTAGIOS = ("primeiro_contato", "ja_visitou", "ja_fez_analise")
VINCULOS = ("clt", "autonomo", "informal", "aposentado", "servidor_publico")
# Acima disso é engano de digitação (centavos sem vírgula, renda anual) e não
# renda mensal de quem procura o Minha Casa Minha Vida.
MAX_RENDA_BRUTA = 100_000
MAX_REGIAO = 60
# Motivo do contato anterior, como o lead contou ("reprovou por renda").
MAX_MOTIVO_CONTATO = 120
RESPOSTAS_SIM_NAO = ("sim", "nao")
# CPF, RG, telefone e CEP têm cinco algarismos seguidos ou mais; bairro não.
# Barra documento num campo de texto livre.
_ALGARISMOS_DEMAIS = re.compile(r"\d{5,}")


def registrar_lead(
    estagio: str | None = None,
    composicao_renda: str | None = None,
    vinculo: str | None = None,
    renda_bruta: Any = None,
    regiao_atual: str | None = None,
    regiao_interesse: str | None = None,
    contato_anterior: str | None = None,
    motivo_contato_anterior: str | None = None,
) -> dict[str, Any]:
    """Confere os dados que o lead contou; quem grava é o atendimento.

    Só os campos enviados voltam: o atendimento atualiza esses e mantém o
    resto. Status do lead e telefone nunca vêm daqui: o telefone é o da
    conversa, e o status é decidido pelo código na passagem. Não há campo
    para CPF, RG ou documento; argumento desconhecido vira erro em executar.
    """
    dados: dict[str, Any] = {}
    for nome, valor, opcoes in (
        ("estagio", estagio, ESTAGIOS),
        ("composicao_renda", composicao_renda, COMPOSICOES_RENDA),
        ("vinculo", vinculo, VINCULOS),
    ):
        bruto = _texto_opcional(nome, valor)
        if bruto is None:
            continue
        escolhido = next((o for o in opcoes if _normalizar(o) == _normalizar(bruto).replace(" ", "_")), None)
        if escolhido is None:
            raise ValueError(f"{nome} deve ser um de: {', '.join(opcoes)}")
        dados[nome] = escolhido
    if renda_bruta is not None:
        dados["renda_bruta"] = _renda(renda_bruta)
    for nome, valor in (("regiao_atual", regiao_atual), ("regiao_interesse", regiao_interesse)):
        texto = " ".join((_texto_opcional(nome, valor) or "").split())
        if not texto:
            continue
        if len(texto) > MAX_REGIAO or _ALGARISMOS_DEMAIS.search(texto) or any(c in texto for c in "{}"):
            raise ValueError(f"{nome} deve ser só o bairro, a região ou a cidade, curto (até {MAX_REGIAO} letras)")
        dados[nome] = texto
    dados.update(_contato_anterior(contato_anterior, motivo_contato_anterior))
    if not dados:
        raise ValueError("nenhum dado para registrar: mande só os campos que o lead contou")
    return {"registrado": dados}


def _contato_anterior(resposta: Any, motivo: Any) -> dict[str, Any]:
    """contato_anterior (sim/nao vira booleano) e o motivo, curto e sem CPF.

    O motivo vem nas palavras do lead e vai para o alerta da corretora: por
    isso o remover_cpf, e por isso curto.
    """
    dados: dict[str, Any] = {}
    bruto = _texto_opcional("contato_anterior", resposta)
    if bruto is not None:
        if _normalizar(bruto) not in RESPOSTAS_SIM_NAO:
            raise ValueError("contato_anterior deve ser sim ou nao")
        dados["contato_anterior"] = _normalizar(bruto) == "sim"
    texto = remover_cpf(" ".join((_texto_opcional("motivo_contato_anterior", motivo) or "").split()))
    if texto:
        if len(texto) > MAX_MOTIVO_CONTATO or any(c in texto for c in "{}"):
            raise ValueError(
                f"motivo_contato_anterior deve ser curto (até {MAX_MOTIVO_CONTATO} letras), "
                "nas palavras do lead, e só se ele contou"
            )
        dados["motivo_contato_anterior"] = texto
        # Quem conta o motivo do contato anterior teve contato anterior.
        dados.setdefault("contato_anterior", True)
    return dados


def _renda(valor: Any) -> float:
    # bool é int em Python: true não pode virar renda 1.
    if isinstance(valor, bool) or not isinstance(valor, (int, float)):
        raise ValueError("renda_bruta deve ser um número em reais, sem texto. Ex.: 3500")
    if not 0 < valor <= MAX_RENDA_BRUTA:
        raise ValueError(f"renda_bruta deve ser a renda mensal em reais, entre 1 e {MAX_RENDA_BRUTA}")
    return round(float(valor), 2)


# --- explicação do programa ----------------------------------------------------

EXPLICAR_PROGRAMA = "explicar_programa"
# O lead não respondeu à pergunta 1: a IA mandava "nao" por falta de opção, e
# a ficha ganhava um primeiro contato que ele nunca disse.
NAO_DISSE = "nao_disse"
ERRO_PEDIU_VISITA = (
    "o lead pediu a visita: não mande a explicação nem faça as perguntas 1, 3, 4 e 5; siga a seção Visita"
)


def explicar_programa(contato_anterior: str, motivo: str | None = None) -> dict[str, Any]:
    """Confere a resposta à pergunta 1; quem manda a explicação (roteiro.md) é o agente.

    contato_anterior é obrigatório: sim se o lead já visitou, fez análise ou
    falou com algum corretor. O motivo, só se ele contou; o agente nunca
    pergunta. Sem contato anterior, é o primeiro contato. Com nao_disse, a
    explicação vai e a ficha fica sem contato_anterior e sem estagio.
    """
    resposta = _texto_opcional("contato_anterior", contato_anterior)
    if resposta is None:
        raise ValueError("falta contato_anterior: sim, nao ou nao_disse, pela resposta do lead à pergunta 1")
    dados: dict[str, Any] = {}
    if _normalizar(resposta).replace(" ", "_") != NAO_DISSE:
        if _normalizar(resposta) not in RESPOSTAS_SIM_NAO:
            raise ValueError("contato_anterior deve ser sim, nao ou nao_disse")
        dados = _contato_anterior(resposta, None)
        if dados["contato_anterior"]:
            dados.update(_contato_anterior(None, motivo))
        else:
            dados["estagio"] = "primeiro_contato"
    return {"explicacao": "o sistema envia a explicação agora; não escreva nada sobre ela", "registrado": dados}


def pedido_de_explicacao(nome: str, resultado_json: str) -> bool:
    """A chamada foi explicar_programa sem erro: o agente manda a explicação e encerra o turno."""
    return nome == EXPLICAR_PROGRAMA and "explicacao" in json.loads(resultado_json)


def dados_do_lead(nome: str, resultado_json: str) -> dict[str, Any] | None:
    """Os dados já conferidos, se a chamada foi registrar_lead ou explicar_programa sem erro."""
    if nome not in (REGISTRAR_LEAD, EXPLICAR_PROGRAMA):
        return None
    resultado = json.loads(resultado_json)
    return resultado.get("registrado") if isinstance(resultado, dict) else None


_FUNCOES = {
    "consultar_regioes": consultar_regioes,
    "consultar_documentos": consultar_documentos,
    "consultar_horarios_plantao": consultar_horarios_plantao,
    "passar_para_corretora": passar_para_corretora,
    REGISTRAR_LEAD: registrar_lead,
    EXPLICAR_PROGRAMA: explicar_programa,
}

NOMES = frozenset(_FUNCOES)
FERRAMENTAS_DA_VISITA = frozenset({CONSULTAR_HORARIOS, "passar_para_corretora"})

FERRAMENTAS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "consultar_regioes",
            "description": (
                "Procura as regiões de São Paulo com lançamento ativo da Corretora Branca: zona, "
                "dormitórios, varanda, vaga e uma referência de localização quando houver. Use "
                "sempre que o lead falar de bairro, região, avenida ou zona. 'encontrou': false "
                "quer dizer que não há lançamento ali; aí 'regioes_com_lancamento' traz onde há. "
                "'em algumas unidades' quer dizer que nem todas têm."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "regiao": {
                        "type": "string",
                        "description": "Bairro, avenida ou região que o lead citou, como ele escreveu. Ex.: Interlagos.",
                    },
                    "zona_sp": {
                        "type": "string",
                        "description": "Zona de São Paulo que o lead citou. Ex.: Zona Sul.",
                    },
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "consultar_documentos",
            "description": (
                "Devolve em 'lista' os documentos para a análise de crédito conforme o tipo de "
                "renda, um por linha, prontos para mandar ao lead sem mudar nada."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "tipo_renda": {
                        "type": "string",
                        "enum": list(TIPOS_RENDA),
                        "description": (
                            "CLT (carteira assinada) ou Autonomo (por conta própria, informal, bico, motorista "
                            "de aplicativo, ou quem comprova a renda pelo imposto de renda)."
                        ),
                    },
                    "composicao_renda": {
                        "type": "string",
                        "enum": list(COMPOSICOES_RENDA),
                        "description": "composta se ele vai juntar renda com mais alguém: a lista avisa que os documentos são de cada pessoa.",
                    },
                    "tipo_renda_outra_pessoa": {
                        "type": "string",
                        "enum": list(TIPOS_RENDA),
                        "description": (
                            "Tipo de renda de quem vai juntar renda com o lead, se ele já disse. Ex.: lead CLT e "
                            "marido autônomo: tipo_renda CLT e tipo_renda_outra_pessoa Autonomo. A lista sai com os "
                            "documentos dos dois, sem repetir."
                        ),
                    },
                },
                "required": ["tipo_renda"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "consultar_horarios_plantao",
            "description": (
                "Devolve só o que a etapa da visita precisa agora: o dia e os horários ou, depois do horário "
                "escolhido, os plantões com o endereço. Siga o 'proximo_passo' e fale só do que veio no resultado. "
                "Use quando o lead quer visitar e já disse o período, a cada etapa (ele escolheu o horário, recusou "
                "os plantões), ou para saber onde fica o plantão."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "periodo": {
                        "type": "string",
                        "enum": list(PERIODOS),
                        "description": "Período que o lead prefere.",
                    },
                    "dia_semana": {
                        "type": "string",
                        "enum": list(DIAS_SEMANA),
                        "description": "Só se o lead pediu um dia da semana. Omita para o próximo dia disponível.",
                    },
                },
                "required": ["periodo"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "passar_para_corretora",
            "description": (
                "Passa a conversa para a Corretora Branca e encerra a sua vez: o sistema manda ao "
                "lead a mensagem de passagem, então não escreva nada junto. Motivos: "
                "visita_escolhida (o lead já escolheu o horário e o plantão, com as palavras "
                "dele, e você já disse o dia; nunca escolha por ele), insistiu_em_valor (terceira "
                "pergunta de valor), irritado (o lead se irritou) e sem_horario (nenhum horário "
                "oferecido serviu e o lead já disse o dia e o horário que prefere, ou ele recusou todos os "
                "locais e já disse a região; preferencia é obrigatória). Se voltar erro, pergunte ao lead o que falta."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "motivo": {"type": "string", "enum": list(MOTIVOS_PASSAGEM)},
                    "dia": {
                        "type": "string",
                        "description": "Só na visita: o dia como veio de consultar_horarios_plantao. Ex.: segunda-feira, 15/12.",
                    },
                    "horario": {
                        "type": "string",
                        "description": "Só na visita: o horário que o lead escolheu, como foi oferecido. Nunca escolha por ele. Ex.: 11h.",
                    },
                    "local": {
                        "type": "string",
                        "description": "Só na visita: o nome do plantão que o lead escolheu, sem o endereço. Nunca escolha por ele. Ex.: Interlagos.",
                    },
                    "preferencia": {
                        "type": "string",
                        "description": "Só em sem_horario: o dia e o horário que o lead disse que prefere, ou a região, se ele recusou todos os locais, curto. Ex.: sábado de manhã; plantão na Zona Leste.",
                    },
                },
                "required": ["motivo"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": REGISTRAR_LEAD,
            "description": (
                "Anota na ficha do lead o que ele acabou de contar. Mande só os campos novos. "
                "Chame na mesma vez de outra ferramenta ou junto com a sua resposta, nunca sozinha "
                "se der para evitar. Não serve para CPF, RG nem documento."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "estagio": {
                        "type": "string",
                        "enum": list(ESTAGIOS),
                        "description": "Resposta do passo 1: primeiro contato, já visitou ou já fez análise de crédito.",
                    },
                    "composicao_renda": {
                        "type": "string",
                        "enum": list(COMPOSICOES_RENDA),
                        "description": "individual (só no nome dele) ou composta (junta renda com mais alguém).",
                    },
                    "vinculo": {
                        "type": "string",
                        "enum": list(VINCULOS),
                        "description": "Como ele trabalha. clt é registrado, carteira assinada.",
                    },
                    "renda_bruta": {
                        "type": "number",
                        "description": "Renda bruta mensal em reais, só se o lead disse o número. Ex.: 3500.",
                    },
                    "regiao_atual": {
                        "type": "string",
                        "description": "Bairro, região ou cidade onde ele mora hoje. Ex.: Grajaú.",
                    },
                    "regiao_interesse": {
                        "type": "string",
                        "description": "Bairro, região ou zona onde ele quer morar. Ex.: Zona Sul.",
                    },
                    "contato_anterior": {
                        "type": "string",
                        "enum": list(RESPOSTAS_SIM_NAO),
                        "description": "sim se ele já visitou, fez análise ou conversou com algum corretor antes.",
                    },
                    "motivo_contato_anterior": {
                        "type": "string",
                        "description": (
                            "Por que não seguiu da outra vez, só se ele contou, curto e nas palavras dele. "
                            "Ex.: reprovou por renda. Nunca pergunte."
                        ),
                    },
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": EXPLICAR_PROGRAMA,
            "description": (
                "Chame logo depois que o lead responder à pergunta 1, seja qual for a resposta, menos se ele "
                "pediu a visita: aí siga a seção Visita. O sistema "
                "envia a explicação do programa, que já termina com a pergunta 3: não escreva a explicação "
                "nem a pergunta 3. Se o lead também perguntou algo, responda em uma frase no texto desta "
                "mesma vez. Uma vez por conversa."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "contato_anterior": {
                        "type": "string",
                        "enum": [*RESPOSTAS_SIM_NAO, NAO_DISSE],
                        "description": (
                            "sim se ele já visitou, fez análise ou conversou com algum corretor antes; nao só se ele "
                            "disse que é o primeiro contato; nao_disse se ele não respondeu isso. Nunca deduza."
                        ),
                    },
                    "motivo": {
                        "type": "string",
                        "description": (
                            "Por que não seguiu da outra vez, só se ele contou, curto e nas palavras dele. "
                            "Ex.: reprovou por renda. Nunca pergunte."
                        ),
                    },
                },
                "required": ["contato_anterior"],
            },
        },
    },
]


def executar(nome: str, argumentos_json: str | None, visita: EscolhaDaVisita | None = None) -> str:
    """Roda a ferramenta pedida pela IA e devolve o resultado em JSON.

    Nunca levanta exceção: o erro volta para a IA, que pode tentar de novo
    ou dizer que vai confirmar com a corretora. visita é o que o código leu
    da conversa, só para as ferramentas de FERRAMENTAS_DA_VISITA.
    """
    funcao = _FUNCOES.get(nome)
    if funcao is None:
        return _json({"erro": f"ferramenta desconhecida: {nome}"})
    try:
        # Há provedor que manda "" ou "null" quando a ferramenta não tem argumento.
        argumentos = json.loads(argumentos_json) if (argumentos_json or "").strip() else {}
    except ValueError:
        return _json({"erro": "argumentos não são um JSON válido"})
    if argumentos is None:
        argumentos = {}
    if not isinstance(argumentos, dict):
        return _json({"erro": "argumentos devem ser um objeto JSON"})
    try:
        # Por fora dos argumentos: "visita" vinda da IA dá erro, não troca o estado.
        extras = {"visita": visita or SEM_ESCOLHA} if nome in FERRAMENTAS_DA_VISITA else {}
        return _json(funcao(**argumentos, **extras))
    except TypeError:
        return _json({"erro": f"argumentos inválidos para {nome}"})
    except ValueError as erro:
        return _json({"erro": str(erro)})


def nao_encontrou(resultado_json: str) -> bool:
    """O resultado de executar() diz "encontrou": false."""
    try:
        resultado = json.loads(resultado_json)
    except ValueError:
        return False
    return isinstance(resultado, dict) and resultado.get("encontrou") is False


def _json(valor: dict[str, Any]) -> str:
    # ensure_ascii=False: acentos legíveis e menos tokens de entrada.
    return json.dumps(valor, ensure_ascii=False)
