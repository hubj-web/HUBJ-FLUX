# -*- coding: utf-8 -*-
"""Mentor flutuante: o que explicar em cada tela. Textos prontos (não gastam IA) e os botões de ação que a IA pode sugerir."""
from flask import url_for

# chave -> (endpoint, rótulo do botão). A IA só pode sugerir ESTAS chaves; o endereço vem do app, nunca do texto da IA.
ACOES = {
    "lancar": ("lanc.novo", "Lançar agora"),
    "extrato": ("lanc.extrato", "Abrir o extrato"),
    "cartao": ("cartao.painel", "Abrir o cartão"),
    "importar_fatura": ("cartao.importar", "Importar a fatura"),
    "categorizar": ("categ.index", "Categorizar compras"),
    "planejar": ("plan.index", "Abrir o planejamento"),
    "planejamento_mensal": ("mensal.index", "Abrir o planejamento mensal"),
    "gastos_fixos": ("mensal.fixos", "Cadastrar gastos fixos"),
    "controle": ("controle.index", "Abrir o controle"),
    "metas": ("metas.index", "Abrir as metas"),
    "relatorios": ("relatorios.index", "Abrir os relatórios"),
    "contas_bancarias": ("config.contas", "Cadastrar contas bancárias"),
    "pessoas": ("config.pessoas", "Cadastrar pessoas"),
    "trilha": ("trilha.index", "Ver o passo a passo"),
    "liberacao": ("mentor.liberacao", "Pedir ao administrador"),
}

_GERAIS = ["O que faço agora?", "Explique os meus números", "Onde posso economizar?"]

# prefixo do endereço -> (nome curto, o que é, o que fazer, chave de ação ou None, perguntas extras)
DICAS = {
    "/": ("Início", "É o resumo do seu mês: o que entrou, o que saiu e o que ainda está planejado.", "Olhe o quadro do mês e os avisos. Se estiver vazio, comece lançando seus gastos.", "lancar", []),
    "/aceite": ("Aceite dos textos", "Aqui você lê e aceita a Política de Privacidade e os Termos de Uso.", "Leia os dois textos, marque que leu e toque em Continuar.", None, []),
    "/privacidade": ("Política de Privacidade", "Aqui está, em palavras simples, o que o app guarda sobre você e por quanto tempo.", "Leia com calma. Dúvidas: escreva para o contato indicado no texto.", None, []),
    "/termos": ("Termos de Uso", "Aqui estão as regras de uso do app, o piloto gratuito e como cancelar.", "Leia com calma antes de aceitar.", None, []),
    "/piloto": ("Termo do piloto", "Uma página com o que você aceita ao participar do piloto gratuito: como cancelar, exportar e excluir.", "Leia com calma. Dúvidas: escreva para o contato indicado no texto.", None, []),
    "/exclusao": ("Exclusão do espaço pedida", "O pedido de exclusão deste espaço está no prazo de 15 dias. Nada foi apagado ainda.", "Se foi engano, toque em desistir. Se for mesmo apagar, baixe antes uma cópia dos seus dados.", None, []),
    "/meus-dados": ("Meus dados", "Aqui você baixa uma cópia de tudo o que o app guarda sobre a sua organização, em planilhas fáceis de abrir.", "Toque em Baixar meus dados e abra o arquivo conferencia.csv para conferir as contagens e somas.", None, []),
    "/lancamentos/transferir": ("Transferir entre contas", "Aqui você move dinheiro entre as suas próprias contas, por exemplo do Banco para a Reserva.", "Escolha de onde sai, para onde vai e o valor. Isso NÃO conta como receita nem como gasto.", "extrato", ["Quando usar transferência?"]),
    "/lancamentos/novo": ("Novo lançamento", "Aqui você registra uma despesa ou uma receita.", "Preencha valor, data e categoria. Quanto mais certinha a categoria, melhor ficam os relatórios.", None, ["Qual categoria devo usar?"]),
    "/lancamentos/recorrentes": ("Lançamentos que se repetem", "Gastos e entradas que acontecem todo mês, como aluguel e salário, ficam cadastrados uma vez só.", "Cadastre o que se repete para não precisar lançar de novo todo mês.", None, []),
    "/extrato": ("Extrato", "Lista todos os seus lançamentos, do mais recente ao mais antigo.", "Use os filtros para achar um gasto. Toque num lançamento para corrigir.", "lancar", ["Qual foi meu maior gasto?"]),
    "/cartao/importar": ("Importar fatura", "Você envia o PDF da fatura do cartão e o app lê cada compra sozinho.", "Escolha o PDF da fatura e confira a revisão antes de confirmar.", None, []),
    "/cartao/categorizar": ("Categorizar compras", "Separa por categoria as compras do cartão que ainda estão sem categoria, começando pelos fornecedores maiores.", "Escolha a categoria dos maiores fornecedores primeiro: resolve a maior parte rápido.", None, ["Por que categorizar?"]),
    "/cartao": ("Cartão de crédito", "Mostra as faturas, as compras e as parcelas do seu cartão.", "Importe a fatura mais recente e depois categorize as compras.", "importar_fatura", ["Quanto vou pagar de cartão nos próximos meses?"]),
    "/planejamento": ("Planejamento", "É onde você define quanto quer gastar em cada categoria no mês.", "Defina um limite para cada categoria. Depois o Controle mostra se você cumpriu.", None, ["Quanto devo reservar por categoria?"]),
    "/planejamento/anual": ("Planejamento anual", "Mostra janeiro a dezembro de uma vez: renda, gastos fixos, parcelas, o que você pretende gastar e quanto sobra em cada mês.", "Meses em vermelho ficam com saldo livre negativo. Use os atalhos para aplicar a renda ou os limites de um mês aos outros.", "planejar", ["Qual mês do ano será o mais apertado?", "Quanto sobra no ano?"]),
    "/lote": ("Categorizar em lote", "Muda a categoria e o “Para quem” (família ou empresa a reembolsar) de várias linhas de uma vez, agrupando o mesmo estabelecimento.", "Marque as linhas, escolha categoria e/ou destino, veja a prévia com quantidade, soma e efeito e só então confirme.", None, ["O que é “a reembolsar”?"]),
    "/extrato/reclassificar": ("Reclassificar lançamento", "Corrige um lançamento já importado: transforma em transferência entre suas contas ou divide a receita em parte recorrente e não recorrente.", "Escolha a opção, veja o efeito nas receitas e nos saldos e só então confirme.", None, ["Quando uma receita é na verdade transferência?"]),
    "/extrato/importar": ("Importar extrato", "Traz de uma vez os lançamentos do extrato do banco (arquivo CSV ou OFX), com uma prévia para conferir antes de salvar.", "Escolha a conta, envie o arquivo e revise a prévia: nada é salvo até você confirmar.", None, ["Como importo o extrato do meu banco?", "O que fazer com as linhas pendentes?"]),
    "/controle": ("Controle", "Compara o que você planejou com o que realmente gastou, categoria por categoria.", "Veja as categorias em vermelho: são as que passaram do planejado.", "planejar", ["Em que categoria estourei?"]),
    "/mensal": ("Planejamento mensal", "Projeta os próximos meses somando gastos fixos, parcelas do cartão e renda.", "Cadastre a renda e os gastos fixos para ver quanto sobra em cada mês.", "gastos_fixos", ["Qual mês será o mais apertado?", "Cabe uma compra parcelada?"]),
    "/listas": ("Lista de compras", "Uma lista compartilhada: alguém cria, quem for ao mercado assume a compra e marca item por item.", "Crie a lista (ou repita a última compra), toque em Assumir compra e marque cada item com um toque.", None, ["Como funciona a lista de compras?"]),
    "/compras": ("Compras detalhadas", "Os itens dos cupons do mercado, para comparar preços entre uma compra e outra. Não cria gasto nem muda seus totais.", "Toque em Novo cupom, cole os itens e, se quiser, ligue ao gasto que já existe.", None, ["Como comparar duas compras?"]),
    "/metas": ("Metas", "Objetivos de poupança, como uma viagem ou uma reserva de emergência.", "Crie uma meta com valor e prazo e vá registrando quanto guardou.", None, ["Quanto preciso guardar por mês?"]),
    "/relatorios": ("Relatórios", "Gráficos e totais do seu dinheiro por período e por categoria.", "Escolha o período e olhe as categorias que mais pesam.", "categorizar", ["Para onde foi meu dinheiro?"]),
    "/configuracoes/contas": ("Contas bancárias", "Cadastro das suas contas com o saldo inicial. Agência e conta são opcionais.", "Cadastre cada conta com o saldo de hoje. É o ponto de partida do controle.", None, []),
    "/configuracoes/pessoas": ("Pessoas", "Quem faz parte da sua família, com foto, mesmo quem não usa o app.", "Cadastre cada pessoa. Dá para colocar uma foto pequena.", None, []),
    "/configuracoes/categorias": ("Categorias", "As categorias que organizam seus gastos e receitas.", "Ajuste os nomes e as palavras-chave para o app categorizar sozinho.", None, []),
    "/configuracoes/cartoes": ("Cartões", "Cadastro dos seus cartões de crédito.", "Confira o dia de fechamento e de vencimento de cada cartão.", None, []),
    "/configuracoes/usuarios": ("Usuários", "Quem tem acesso ao app e com qual papel.", "Convide as pessoas da família pelo e-mail. Administrador vê tudo; membro vê só o dia a dia.", None, []),
    "/configuracoes": ("Configurações", "Reúne os cadastros do app: contas, cartões, pessoas, categorias e usuários.", "Comece pelas contas bancárias e pelas pessoas.", "contas_bancarias", []),
    "/alertas": ("Alertas", "Avisos do app sobre vencimentos, planejamento estourado e outros.", "Abra o aviso para ir direto à tela do assunto.", None, []),
    "/lembretes": ("Lembretes de vencimento", "Lembretes de contas e impostos com data certa.", "Cadastre o que vence todo mês para o app avisar antes.", None, []),
    "/folha": ("Holerite e folha", "Importe o contracheque em PDF para acompanhar salário, descontos e dívidas.", "Importe o holerite do mês e confira o resumo.", None, []),
    "/contas": ("Contas a pagar e a receber", "O que a empresa deve pagar e o que tem a receber, com vencimento.", "Cadastre as contas com data de vencimento: o app avisa antes de vencer.", None, ["O que vence esta semana?"]),
    "/entre-espacos": ("Família × Empresa", "Registra o dinheiro que passa entre a família e a empresa, como pró-labore e aportes.", "Registre cada passagem como transferência, para não contar em dobro.", None, []),
    "/financeiro": ("Resultado e fluxo de caixa", "Mostra o lucro do mês e o caixa previsto, que são coisas diferentes.", "Olhe o resultado e o fluxo todo mês, antes de decidir um gasto grande.", None, ["Meu caixa fica negativo?"]),
    "/consolidado": ("Meu dinheiro total", "Soma família e empresas sem contar em dobro o que só passou de um bolso para o outro.", "Use para ter o quadro completo do seu dinheiro.", None, []),
    "/empresas": ("Acerto Família × Empresa", "Mostra quem pagou o quê entre a família e a empresa e o que ficou a acertar.", "Confira o acerto do mês antes de fazer a transferência.", None, []),
    "/trilha": ("Passo a passo", "A lista de primeiros passos para organizar seu dinheiro, na ordem certa.", "Faça o próximo passo. Os que o app detecta se marcam sozinhos.", None, []),
    "/mais": ("Mais", "O menu com todas as telas do app.", "Procure aqui o que não está na barra de baixo.", None, []),
}
GENERICA = ("Esta tela", "Posso te explicar o que há aqui e o que fazer em seguida.", "Pergunte o que quiser sobre esta tela.", None, [])


def achar(caminho):
    """A dica da tela: o prefixo mais longo que casa com o endereço. Endereço estranho cai na genérica."""
    c = (caminho or "/").split("?")[0]
    if not c.startswith("/") or len(c) > 200:
        return "generica", GENERICA
    if c == "/":
        return "/", DICAS["/"]
    melhor = ""
    for k in DICAS:
        if k != "/" and (c == k or c.startswith(k + "/")) and len(k) > len(melhor):
            melhor = k
    return (melhor, DICAS[melhor]) if melhor else ("generica", GENERICA)


def chave_vista(prefixo):
    return "tela:" + prefixo


def perguntas(dica):
    return (list(dica[4]) + _GERAIS)[:3]


def acao(chave):
    """(url, rótulo) de uma chave conhecida; None para qualquer outra coisa."""
    if chave in ACOES:
        ep, rotulo = ACOES[chave]
        return url_for(ep), rotulo
    return None
