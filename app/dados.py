"""O que o agente sabe das planilhas da corretora: regiões, documentos e agenda do plantão.

Lê os dados já validados (app/fonte_dados.py) e devolve só o que pode chegar
ao lead. Nada aqui lê o texto do lead nem chama a IA.
"""

import re
import unicodedata
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

from app.fonte_dados import DIAS_SEMANA, LINHAS_DA_COMPOSICAO, TIPOS_RENDA, Dados, carregar_dados, separar_locais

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
# Como o lead fala o dia; mesma ordem de date.weekday().
NOMES_DIAS = ("segunda-feira", "terça-feira", "quarta-feira", "quinta-feira", "sexta-feira", "sábado", "domingo")
# Dois horários por período, decididos aqui e não pela IA: ela oferecia
# horário fora da janela ou de dia sem plantão. Os testes conferem que
# cabem nas janelas da agenda_plantao.csv.
HORARIOS_POR_PERIODO = {"manha": ("9h", "11h"), "tarde": ("14h", "16h"), "noite": ("19h", "19h30")}

# "ambos" na planilha quer dizer que há unidades com e sem. Traduzido aqui
# para a IA não ler como "todas têm" (o prompt proíbe dizer isso).
_ALGUMAS_UNIDADES = "em algumas unidades"
# Palavras que não ajudam a achar a região: "Avenida Giovanni Gronchi" e
# "Av. Giovanni Gronchi" casam.
_PALAVRAS_VAZIAS = frozenset({"av", "avenida"})
# Termo curto demais ("a", "sp") casaria com tudo.
_MENOR_TERMO = 3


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


# --- agenda do plantão ---------------------------------------------------------


def nome_do_dia(dia: date) -> str:
    """ "segunda-feira, 28/12", sempre em minúsculas."""
    return f"{NOMES_DIAS[dia.weekday()]}, {dia:%d/%m}"


def periodo_do_horario(horario: str) -> str:
    return next(p for p, horarios in HORARIOS_POR_PERIODO.items() if horario in horarios)


def _linha_da_agenda(dados: Dados, dia: date) -> dict[str, str] | None:
    return next((l for l in dados["agenda_plantao.csv"] if l["dia_semana"] == DIAS_SEMANA[dia.weekday()]), None)


def _proximo_dia(dados: Dados, hoje: date, periodo: str, indice_dia: int | None, local: str | None) -> date | None:
    """Primeiro dia com plantão no período, a partir de amanhã; com local, só dia em que ele atende.

    Pula domingo, 25/12, 01/01, a noite de 24/12 e 31/12, dia inativo e
    período "Apenas combinando".
    """
    for desloc in range(1, _DIAS_DE_BUSCA + 1):
        dia = hoje + timedelta(days=desloc)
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


def _todos_os_locais(dados: Dados) -> list[str]:
    """Plantões da agenda, sem repetir, na ordem da planilha (que é a prioridade)."""
    locais: list[str] = []
    for linha in dados["agenda_plantao.csv"]:
        locais.extend(l for l in separar_locais(linha["local_plantao"]) if l not in locais)
    return locais


@dataclass(frozen=True)
class Agenda:
    """A agenda de uma versão das planilhas, vista de um dia."""

    dados: Dados
    hoje: date

    def proximo(self, periodo: str, dia: date | None = None, plantao: str | None = None) -> date | None:
        """O primeiro dia com plantão no período, a partir de amanhã; com dia, só ele."""
        if dia is None:
            return _proximo_dia(self.dados, self.hoje, periodo, None, plantao)
        atende = dia > self.hoje and _tem_plantao(dia, _linha_da_agenda(self.dados, dia), periodo)
        return dia if atende and (plantao is None or plantao in self.plantoes(dia)) else None

    def primeiro_periodo(self, dia: date | None = None) -> str:
        """O primeiro período com plantão, na ordem do dia; sem nenhum, manhã."""
        return next((p for p in PERIODOS if self.proximo(p, dia)), PERIODOS[0])

    def plantoes(self, dia: date | None = None) -> list[str]:
        """Na ordem da planilha, que é a de prioridade."""
        if dia is None:
            return _todos_os_locais(self.dados)
        linha = _linha_da_agenda(self.dados, dia)
        return separar_locais(linha["local_plantao"]) if linha else []

    def endereco(self, plantao: str) -> str:
        return _com_endereco([plantao], self.dados)[0]["endereco"]

    def data(self, valor: str) -> date:
        """O dia de um valor da leitura: hoje, amanha, um dia da semana ou dd/mm. A próxima vez dele."""
        if valor == "hoje":
            return self.hoje
        if valor == "amanha":
            return self.hoje + timedelta(days=1)
        if "/" in valor:
            dia, mes = map(int, valor.split("/"))
            for ano in range(self.hoje.year, self.hoje.year + 9):  # 29/02 só existe em ano bissexto
                try:
                    data = date(ano, mes, dia)
                except ValueError:
                    continue
                if data >= self.hoje:
                    return data
            raise ValueError("data que não existe")
        return self.hoje + timedelta(days=(_indice_do_dia(valor) - self.hoje.weekday() - 1) % 7 + 1)
