# Preços pelas páginas que você salva no Chrome

O PriceCharting recusa programas (checagem contra robôs) e é a única fonte de preço de carta graduada
(slab), de carta solta LP e do modo grading. Em vez de insistir, o scanner lê as páginas que a própria
pessoa abriu e salvou no navegador dela. Sem custo e sem instalar nada. É o mesmo formato do scanner do
eBay: a página salva para um serve ao outro.

## Como usar

1. `python -m comc_scanner scan --group 3 --slabs-only --paginas-salvas data/pricecharting`
   A primeira busca lê a COMC e grava `data/pricecharting/abrir.html` com até 25 cartas.
2. Abra `abrir.html` no Chrome. Cada link é uma busca no PriceCharting: se aparecer uma lista, clique na carta
   com o mesmo nome, número, coleção e versão. Na página da carta, confira a moeda USD no rodapé e salve com
   Ctrl+S, tipo **Página da web, somente HTML**, na mesma pasta. Qualquer nome de arquivo serve.
3. Rode o mesmo comando de novo. Cada arquivo vale por 24 horas.

Uma página serve para todas as notas da mesma carta. Reverse, 1st Edition e Shadowless têm página própria, e
a lista diz qual é a versão ("comum" = nome sem colchetes). Carta que não existe no site: pule. Depois de
pedida em duas buscas sem aparecer, ela vai para o fim da lista (contagem em `pedidas.json`).

Cada rodada pede até 25 cartas e exige repetir a busca na COMC, então comece por um grupo ou poucos sets
(`--sets "Base Set"`), não por `--group all`.

## O que aparece quando falta página

- No terminal: `FALTA SALVAR N página(s)`, com o caminho da lista.
- Na entrega: `FALTARAM PREÇOS`, com quantas ofertas ficaram sem avaliação. Não é "carta sem venda".
- Arquivo recusado aparece com o motivo: tela de bloqueio, arquivo cortado, página traduzida, moeda diferente
  de USD, mais de 24 horas, vendas ilegíveis ou formato "arquivo único" (`.mhtml`).

## Ordem da lista

Alterna carta sem preço nenhum (slab, LP, grading) com carta solta já aprovada que só espera a conferência
com vendas reais. Dentro de cada fila, primeiro a que está mais barata em relação à carta SOLTA no
TCGplayer. Isso é só um palpite de qual abrir antes: slab nunca é comparado com preço de carta solta.

## Decisões (2026-12-22)

- **Sem navegador automático no PriceCharting.** Dirigir um Chrome por programa para passar pela checagem
  contra robôs seria contornar um bloqueio que é do site. Neste modo o programa não acessa o PriceCharting.
- **Termos do site.** Os [termos](https://www.pricecharting.com/page/terms-of-service) pedem assinatura paga
  para usar os preços em "Internal Business Purposes". Decisão do operador; o programa não resolve isso. Não
  publicar nem repassar os preços.
- Os arquivos ficam só no computador (`data/` está fora do Git) e podem conter o nome da conta logada.

## Falta validar no PC

Uma página salva por Ctrl+S de verdade (o leitor foi testado com páginas reais guardadas em setembro e novembro de 2026) e
se 25 páginas por vez é um número confortável.
