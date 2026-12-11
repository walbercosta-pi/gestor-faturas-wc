import io
import re
import pandas as pd
import pdfplumber
import pytesseract
import streamlit as st
from pdf2image import convert_from_bytes

st.set_page_config(
    page_title="Plano Inteligente de Quitação de Faturas",
    page_icon="💳",
    layout="wide",
)

# ==============================================================================
# MOTOR DE EXTRAÇÃO E PARSING DE FATURAS (TEXTO NATIVO + OCR)
# ==============================================================================


def extrair_texto_pdf(arquivo_bytes: bytes) -> str:
    """Extrai texto nativo do PDF; caso seja imagem, aciona OCR via Tesseract."""
    texto_completo = ""
    with pdfplumber.open(io.BytesIO(arquivo_bytes)) as pdf:
        for pagina in pdf.pages:
            texto = pagina.extract_text()
            if texto:
                texto_completo += texto + "\n"

    # Fallback para OCR se o PDF for escaneado ou protegido contra cópia de texto
    if len(texto_completo.strip()) < 50:
        imagens = convert_from_bytes(arquivo_bytes)
        for img in imagens:
            texto_completo += (
                pytesseract.image_to_string(img, lang="por") + "\n"
            )

    return texto_completo


def identificar_instituicao(texto: str, nome_arquivo: str) -> str:
    """Identifica o banco emissor da fatura por palavras-chave."""
    bancos = {
        "Nubank": r"nubank|nu pagamentos",
        "Itaú": r"ita[uú]|itaucard",
        "Bradesco": r"bradesco|bradescard",
        "Banco do Brasil": r"banco do brasil|ourocard",
        "Santander": r"santander|way",
        "Caixa": r"caixa econ[oô]mica|cart[oõ]es caixa",
        "Inter": r"banco inter|inter",
        "C6 Bank": r"c6 bank|c6\s",
        "XP": r"banco xp|xp investimentos",
        "BTG Pactual": r"btg pactual",
        "Sicredi": r"sicredi",
        "Sicoob": r"sicoob",
        "Mercado Pago": r"mercado pago",
        "PicPay": r"picpay",
    }
    texto_lower = texto.lower()
    for nome, padrao in bancos.items():
        if re.search(padrao, texto_lower):
            return nome
    return f"Cartão ({nome_arquivo[:15]})"


def limpar_valor_brl(valor_str: str) -> float:
    """Converte string monetária brasileira (1.234,56) para float."""
    limpo = valor_str.replace(".", "").replace(",", ".").strip()
    try:
        return float(limpo)
    except ValueError:
        return 0.0


def analisar_fatura(texto: str, nome_arquivo: str) -> dict:
    """Extrai valor total, pagamento mínimo (ou estimado) e vencimento."""
    instituicao = identificar_instituicao(texto, nome_arquivo)

    # Captura todos os valores monetários no formato R$ X.XXX,XX ou X.XXX,XX
    padrao_valores = r"(?:R\$\s*)?(\d{1,3}(?:\.\d{3})*,\d{2})"

    # 1. Busca contextual pelo Total da Fatura
    valor_total = 0.0
    padroes_total = [
        r"(?:total\s+(?:da\s+)?fatura|valor\s+total|total\s+a\s+pagar)[^\d]{0,30}(?:R\$\s*)?(\d{1,3}(?:\.\d{3})*,\d{2})",
        r"(?:R\$\s*)?(\d{1,3}(?:\.\d{3})*,\d{2})\s*(?:total\s+(?:da\s+)?fatura|vencimento)",
    ]
    for p in padroes_total:
        match = re.search(p, texto, re.IGNORECASE)
        if match:
            valor_total = limpar_valor_brl(match.group(1))
            break

    # Se não achou pelo rótulo, pega o maior valor plausível da fatura (heurística)
    if valor_total == 0.0:
        todos_valores = [
            limpar_valor_brl(v) for v in re.findall(padrao_valores, texto)
        ]
        todos_valores = [v for v in todos_valores if 10.0 <= v <= 500000.0]
        if todos_valores:
            valor_total = max(todos_valores)

    # 2. Busca pelo Pagamento Mínimo (padrão regulatório costuma girar em torno de 15%)
    valor_minimo = 0.0
    match_min = re.search(
        r"(?:pagamento\s+m[ií]nimo|m[ií]nimo)[^\d]{0,30}(?:R\$\s*)?(\d{1,3}(?:\.\d{3})*,\d{2})",
        texto,
        re.IGNORECASE,
    )
    if match_min:
        valor_minimo = limpar_valor_brl(match_min.group(1))
    else:
        valor_minimo = round(valor_total * 0.15, 2)

    # 3. Busca pela Data de Vencimento
    match_venc = re.search(
        r"(?:vencimento|vence\s+em)[^\d]{0,20}(\d{2}/\d{2}/\d{4})",
        texto,
        re.IGNORECASE,
    )
    vencimento = match_venc.group(1) if match_venc else "Não identificado"

    return {
        "Arquivo": nome_arquivo,
        "Instituição": instituicao,
        "Vencimento": vencimento,
        "Valor Total (R$)": valor_total,
        "Mínimo Estimado (R$)": valor_minimo,
        "Juros Rotativo Est. (% a.m.)": 14.5,  # Média de mercado editável pelo usuário
    }


# ==============================================================================
# MOTOR FINANCEIRO DE ESTRATÉGIAS DE QUITAÇÃO
# ==============================================================================


def gerar_estrategias(df_faturas: pd.DataFrame, capacidade_pagamento: float):
    """Calcula alocação proporcional, avalanche e bola de neve para manter adimplência."""
    total_divida = df_faturas["Valor Total (R$)"].sum()
    total_minimos = df_faturas["Mínimo Estimado (R$)"].sum()

    df = df_faturas.copy()

    # Cenário A: Capacidade cobre 100% das faturas
    if capacidade_pagamento >= total_divida:
        df["Alocação Sugerida (R$)"] = df["Valor Total (R$)"]
        df["Saldo Remanescente (R$)"] = 0.0
        df["Status"] = "Quitação Integral (Sem Juros)"
        return (
            "SAUDAVEL",
            df,
            "Sua renda disponível cobre 100% das faturas sem comprometer suas despesas essenciais.",
        )

    # Cenário B: Capacidade cobre pelo menos os mínimos (evita inadimplência/negativação),
    # mas exige estratégia para o saldo restante (Avalanche: maior juros primeiro)
    elif capacidade_pagamento >= total_minimos:
        excedente = capacidade_pagamento - total_minimos
        df = df.sort_values(
            by=["Juros Rotativo Est. (% a.m.)", "Valor Total (R$)"],
            ascending=[False, True],
        ).reset_index(drop=True)

        alocacoes = []
        for _, row in df.iterrows():
            base = row["Mínimo Estimado (R$)"]
            faltante_fatura = row["Valor Total (R$)"] - base
            extra = min(excedente, faltante_fatura)
            excedente -= extra
            alocacoes.append(round(base + extra, 2))

        df["Alocação Sugerida (R$)"] = alocacoes
        df["Saldo Remanescente (R$)"] = (
            df["Valor Total (R$)"] - df["Alocação Sugerida (R$)"]
        ).round(2)
        df["Status"] = df["Saldo Remanescente (R$)"].apply(
            lambda x: (
                "Quitado no Mês"
                if x == 0
                else "Mínimo Coberto + Amortização (Parcelar Saldo)"
            )
        )
        msg = (
            "Capacidade cobre os mínimos de todos os cartões (evitando mora e negativação) "
            "e direciona o excedente pelo método **Avalanche** (faturas com maior taxa de juros primeiro). "
            "Recomenda-se converter o saldo remanescente em **parcelamento de fatura** (juros menores que o rotativo)."
        )
        return "ATENCAO", df, msg

    # Cenário C: Capacidade inferior à soma dos mínimos (Risco de Superendividamento)
    else:
        # Rateio proporcional isonômico entre credores (preserva boa-fé e mínimo existencial)
        df["Peso (%)"] = df["Valor Total (R$)"] / total_divida
        df["Alocação Sugerida (R$)"] = (
            df["Peso (%)"] * capacidade_pagamento
        ).round(2)
        df["Saldo Remanescente (R$)"] = (
            df["Valor Total (R$)"] - df["Alocação Sugerida (R$)"]
        ).round(2)
        df["Status"] = "Rateio Proporcional (Repactuação Necessária)"
        msg = (
            "A renda disponível após despesas essenciais é inferior à soma dos pagamentos mínimos. "
            "Evite entrar no crédito rotativo descontrolado: utilize a **alocação proporcional** abaixo "
            "para propor acordo de parcelamento unificado ou repactuação por superendividamento (Lei 14.181/2021)."
        )
        return "CRITICO", df, msg


# ==============================================================================
# INTERFACE STREAMLIT
# ==============================================================================

st.title("💳 Consolidador de Faturas & Plano Saudável de Quitação")
st.markdown(
    "Faça o upload das faturas em PDF para consolidação automática e cálculo de pagamento "
    "baseado na sua **capacidade real de pagamento**, preservando seu orçamento essencial."
)

with st.sidebar:
    st.header("1. Orçamento & Mínimo Existencial")
    renda_liquida = st.number_input(
        "Renda Líquida Mensal (R$)",
        min_value=0.0,
        value=5000.0,
        step=100.0,
    )
    despesas_essenciais = st.number_input(
        "Despesas Essenciais Fixas (Moradia, Alimentação, Saúde, Luz/Água) (R$)",
        min_value=0.0,
        value=3200.0,
        step=100.0,
        help="Valor intocável para garantir sua subsistência digna.",
    )
    reserva_seguranca = st.number_input(
        "Margem de Segurança / Imprevistos (R$)",
        min_value=0.0,
        value=300.0,
        step=50.0,
    )

    capacidade_real = max(
        0.0, renda_liquida - despesas_essenciais - reserva_seguranca
    )

    st.divider()
    st.metric(
        "Capacidade Saudável para Faturas",
        f"R$ {capacidade_real:,.2f}".replace(",", "X")
        .replace(".", ",")
        .replace("X", "."),
    )

st.header("2. Upload das Faturas de Cartão de Crédito")
arquivos = st.file_uploader(
    "Selecione uma ou mais faturas (PDF nativo ou escaneado)",
    type=["pdf"],
    accept_multiple_files=True,
)

if arquivos:
    if "dados_faturas" not in st.session_state or st.button(
        "Reprocessar Arquivos"
    ):
        lista_resultados = []
        with st.spinner("Lendo faturas e extraindo valores..."):
            for arq in arquivos:
                texto = extrair_texto_pdf(arq.read())
                dados = analisar_fatura(texto, arq.name)
                lista_resultados.append(dados)
        st.session_state["dados_faturas"] = pd.DataFrame(lista_resultados)

    st.subheader("Conferência e Ajuste dos Dados Extraídos")
    st.caption(
        "Você pode editar qualquer valor, vencimento ou taxa de juros diretamente na tabela abaixo antes de gerar o plano."
    )

    df_editado = st.data_editor(
        st.session_state["dados_faturas"],
        num_rows="dynamic",
        use_container_width=True,
        column_config={
            "Valor Total (R$)": st.column_config.NumberColumn(
                format="R$ %.2f"
            ),
            "Mínimo Estimado (R$)": st.column_config.NumberColumn(
                format="R$ %.2f"
            ),
            "Juros Rotativo Est. (% a.m.)": st.column_config.NumberColumn(
                format="%.2f%%"
            ),
        },
    )

    st.divider()
    st.header("3. Diagnóstico e Plano de Pagamento Recomendado")

    total_faturas = df_editado["Valor Total (R$)"].sum()
    total_minimos = df_editado["Mínimo Estimado (R$)"].sum()
    comprometimento = (
        (total_faturas / renda_liquida * 100) if renda_liquida > 0 else 0
    )

    col1, col2, col3, col4 = st.columns(4)
    col1.metric("Total Consolidado", f"R$ {total_faturas:,.2f}")
    col2.metric("Soma dos Mínimos", f"R$ {total_minimos:,.2f}")
    col3.metric("Orçamento Disponível", f"R$ {capacidade_real:,.2f}")
    col4.metric("Comprometimento da Renda", f"{comprometimento:.1f}%")

    status_plano, df_plano, orientacao = gerar_estrategias(
        df_editado, capacidade_real
    )

    if status_plano == "SAUDAVEL":
        st.success(orientacao)
    elif status_plano == "ATENCAO":
        st.warning(orientacao)
    else:
        st.error(orientacao)

    st.dataframe(
        df_plano[
            [
                "Instituição",
                "Vencimento",
                "Valor Total (R$)",
                "Mínimo Estimado (R$)",
                "Alocação Sugerida (R$)",
                "Saldo Remanescente (R$)",
                "Status",
            ]
        ],
        use_container_width=True,
        hide_index=True,
    )

    # Exportação do Plano em CSV
    csv = df_plano.to_csv(index=False, sep=";", decimal=",").encode("utf-8-sig")
    st.download_button(
        label="📥 Baixar Plano de Pagamento (CSV / Excel)",
        data=csv,
        file_name="plano_quitacao_faturas.csv",
        mime="text/csv",
    )

    # Recomendações Técnicas de Execução
    with st.expander(
        "📌 Diretrizes Técnicas para Execução Saudável", expanded=True
    ):
        st.markdown(
            """
            1. **Regra de Ouro contra o Rotativo:** Nunca pague apenas o mínimo deixando o restante cair no crédito rotativo automático. Se houver `Saldo Remanescente`, contrate o **Parcelamento de Fatura** antes do vencimento (taxas costumam ser de 30% a 50% menores que o rotativo) ou substitua por linha de crédito mais barata (consignado ou empréstimo pessoal com garantia).
            2. **Bloqueio Temporário de Uso:** Cartões que ficarem com saldo remanescente devem ter o uso suspenso até a liquidação, evitando o efeito *bola de neve* sobre novas compras (que perdem o prazo de carência sem juros).
            3. **Sincronização de Vencimentos:** Ajuste a data de vencimento de todas as faturas para **2 a 5 dias após o recebimento da sua renda principal**, eliminando atrasos por descasamento de fluxo de caixa.
            """
        )
else:
    st.info(
        "Aguardando o upload das faturas em PDF na área acima para iniciar o diagnóstico."
    )