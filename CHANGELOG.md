# Changelog

## Sem versão — 2026-12-24 — "a conferir" fora do cálculo de arbitragem

- Regra do Matheus: "Na dúvida, excluir a oferta do cálculo de arbitragem." Toda linha `MATCH_REVIEW` sai **sem margem, ROI nem
  spread** (no modo grading, sem pontos, retorno, empate nem valor esperado) e fica fora do ranking, do Top N, dos totais e do
  `--sensitivity`. Ela aparece só em "A conferir", na ordem da coleta, com os dois preços, os dois links e o motivo.
- O topo da lista conta as linhas por motivo; com mais de um, a linha conta só no primeiro.
- **Régua não é dúvida:** no modo grading, a linha cujo único motivo é `VE<0` sai como `ABAIXO_DA_REGUA`, com a conta à vista, numa
  lista própria, fora do ranking, do Top N e dos totais. Com qualquer dúvida junto, vai para "A conferir".
- **JSON:** as linhas a conferir saíram de `deals` para `review` (e as abaixo da régua para `below_rule`); `count` conta só as OK. **CSV:** vêm depois das OK, com o status e
  sem margem. JSON antigo é lido do mesmo jeito.
- **Versão sem preço próprio:** "Mirror" (sempre), "Promo", "Non-Holo", "Holo", "Unlimited" e outro termo que a referência não
  confirma mandam a oferta para conferir, em carta solta, LP e slab, em qualquer campo.
- **Mais de um acabamento possível:** "Holo"/"Foil" em carta com Holofoil e Reverse, e oferta sem rótulo em carta com Normal e
  Holofoil ou Normal e Unlimited, vão a conferir mesmo com o menor preço.
- **Versão mais cara** que a mais barata da mesma carta vai a conferir. A Reverse tem motivo próprio: "Reverse mais cara: conferir à mão".
- **Liquidez não verificada:** carta solta sem comparação com pelo menos 3 vendas reais sai como `ABAIXO_DA_REGUA`, com a margem à
  vista, fora do ranking e dos totais. Antes era só nota.
- **Duas leituras da mesma oferta:** a leitura com dúvida vence a limpa, e a oferta aparece uma vez só.
- **Uma porta só:** `classify_row` decide limpa ou a conferir em carta solta, LP, slab, graduação e JSON relido.
- **Arquivo antigo:** linha de JSON gravado antes desta regra (sem o campo `version_doubts`) sai a conferir, com o motivo
  "gravada antes da regra: refazer o scan".
- **TCGdex:** acabamento listado sem preço no dia conta como possível.
- **Vendas** Confetti, Galaxy Holo, Gold Border, Altered, Off Center, Holo Bleed, Build A Bear, McDonald's e GameStop saem da mediana.

## Sem versão — 2026-12-24 — um leitor só para a versão da carta

- **Descrição da oferta:** "Snowflake", "Red Cheeks", "Cracked Ice" ou outra palavra a mais escrita só na descrição manda a oferta
  para conferir. Set, número, ano e raridade não contam.
- **Venda de outra impressão** (Stamped, Pokemon League, Prize Pack, Snowflake, Toys R Us, 4th Print…) sai da mediana quando o
  produto não diz o mesmo. A lista é `_PRINT_RE`, em `pricecharting_client.py`; impressão nova: acrescentar lá.
- **Erro de impressão e desenho:** venda "Miscut", "Misprint", "Crimped", "Double Print" ou "Sketch" sai da mediana. "Cracked-Ice",
  "Snow Flake" e "PrizePack" são lidos como as grafias comuns, e "Autograph" como "Autographed".
- **"Yellow Cheeks"** é o Pikachu comum do Base Set: a venda volta à mediana. Na oferta, continua indo para conferir.
- **Acento:** "Pokémon Center Lady" e "Pokemon Center Lady" são o mesmo nome.
- **"Masterball" e "Master Ball"** escolhem o mesmo produto.
- **Trainer com nome de bola:** "Super Rare" e "1st Edition" na frente não são outra carta. "Red Master Ball", "N Master Ball" e
  "May Master Ball" são, quando o nome abre o título da venda, também depois do ano ("2024 Pokemon Red Master Ball").

## Sem versão — 2026-12-24 — versão da carta conferida também em LP e slab

- **Versão só no set da oferta** ("… - Base - Stamped", "- Pokemon League", "- Prize Pack") vai para conferir em NM, LP e slab.
- **Versão só no nome do produto** ("(Red Cheeks)", "(Prize Pack)", "(Stamped)") também. Arte, raridade, número da carta e
  letra não contam.
- **LP e slab:** se a oferta e o produto dizem "(Stamped)", mas o preço veio da página da carta comum, a linha vai para conferir.
- **Trainer com nome de bola:** a venda só sai da mediana quando cita outra carta. "GEM MT", "Low Pop" e "Free Shipping"
  não a descartam mais. Os nomes de Pokémon ficam em `comc_scanner/pokemon_names.py`; geração nova: acrescentar lá.

## Sem versão — 2026-12-24 — todo campo da oferta entra na comparação

- **Etiqueta do slab, título e set** agora são lidos junto com a descrição: "Eevee [PSA 10 Stamped]" e "Snowflake Eevee" vão para
  conferir; "… - Base - Stamped" casa com o produto "(Stamped)" e não perde mais a confiança.
- **Raridade não é versão:** "Illustration Rare", "Ultra Rare", "Uncommon" e "Trainer Gallery" não mandam para conferir. O carimbo ao
  lado delas continua valendo.
- **Venda da Trainer com nome de bola:** "Master Ball (Eevee)", "[Pikachu]" e "Iono Master Ball" ficam fora da mediana. Treinador
  novo: acrescentar em `comc_scanner/pokemon_names.py`.
- **`--group all`:** a oferta já avaliada no grupo do próprio set não aparece mais como "sem preço". O contador de carta de outro set só
  soma o que foi para conferir.
- As capturas de teste da COMC tiveram as chaves públicas do site trocadas por texto falso; o histórico antigo do git ainda as tem.

## Sem versão — 2026-12-24 — planilha e pasta das páginas salvas

- **Texto do vendedor no CSV:** o que começa com "=", "+", "-" ou "@" ganha um apóstrofo e não vira fórmula no Excel.
- **`--paginas-salvas`:** avisa quando a pasta está dentro do repositório e fora de `data/`, porque a página salva pode
  mostrar o nome da conta e ir junto num commit. Só avisa; não para.

## 0.7.1 — 2026-12-23 — padrão de bola e set irmão não usam mais o preço de outra carta

- "Eevee (Master Ball Pattern)", "(Poke Ball Pattern)", "Master Ball Foil" e as outras bolas agora
  são reconhecidas como versão própria. Antes o slab e a LP dessas cartas usavam a página de preço
  da carta comum; agora saem em "conferir", sem preço.
- Venda de cópia com bola não entra mais na conta da carta comum. A carta Trainer que se chama
  "Master Ball" ou "Poke Ball" continua com a página dela.
- Carta de um set que não foi carregado no run (Base Set 2 na vitrine de outro set) não recebe mais
  o preço de um set parecido, nem some: aparece em "conferir".
- Padrão especial (bola, Energy Symbol, Team Rocket) só na oferta ou só no produto do TCGplayer
  deixa a oferta em "conferir", sem preço, para carta solta e slab. Antes a carta comum podia sair
  com o preço do padrão, e o padrão sumia por "margem baixa" contra o preço da comum.
- A bola escrita sem a palavra "pattern" ("Eevee Master Ball") também conta como padrão.
- Carta Trainer com nome de bola: a "Nest Ball" não aceita mais venda "Nest Ball Poke Ball", e a
  "Master Ball" reverse voltou a usar as vendas da própria página.
- O resumo do modo grading mostra as ofertas em "conferir", inclusive a do padrão especial.
- O nome da bola só é ignorado quando a carta inteira é a Trainer ("Nest Ball", "Rocket's Master
  Ball"). A "Eevee" comum não recebe mais o preço de um produto "Eevee Master Ball".
- Bola fora da lista conta pelo nome dela, e padrão sem nome conhecido nunca é igual a outro: os
  dois casos vão para "conferir" quando não há certeza.
- Um padrão reconhecido não esconde mais o resto da versão: "(Master Ball Pattern) (Pokemon League)"
  pede revisão se o produto não tem "Pokemon League". "(Staff)" só no produto também pede revisão.
- Modo grading: carta com padrão, sem página, sem venda comparável ou com a fonte fora do ar aparece
  em "conferir". Antes sumia. A conta que não paga o custo continua fora.

## 0.7.0 — 2026-12-22 — slabs avaliados de novo, com páginas salvas à mão

- `scan --paginas-salvas PASTA`: preços do PriceCharting lidos das páginas que o operador abriu e
  salvou no Chrome dele (mesmo formato do scanner do eBay), sem acessar o site. Vale para slabs,
  LP, modo grading e a conferência da carta solta. O que falta sai em `PASTA/abrir.html`.
- A versão da carta (comum, reverse, 1st, shadowless) tem que ser a da página salva; sem ela a
  oferta fica sem avaliação, contada à parte e avisada no topo da entrega (`FALTARAM PREÇOS`).
- Sem a opção, tudo continua como antes.

## 0.6.0 — 2026-12-22 — sinais de referência duvidosa na carta solta

Pedido do operador ("Aplique os cinco"), para reduzir oferta falsa:
- `market÷médio(m)`: o market do TCGplayer passa de 1,4× o preço médio dos anúncios →
  MATCH_REVIEW (vale também para o valor cru do modo grading).
- `market÷menor-anúncio(m)`: passa de 2× o menor anúncio → MATCH_REVIEW; em set antigo (até 2019), só nota.
- `TCGplayer-a-partir-de(m)`: já existe cópia no TCGplayer pelo preço da COMC ou menos (nota, só em set recente).
- `sem-checagem-de-vendas`: a trava que compara com vendas reais do PriceCharting não rodou
  para a carta (site bloqueado ou carta sem página). Antes a linha saía OK sem avisar. A entrega
  mostra no topo em quantas cartas isso aconteceu.
- O JSON do run ganha `tcg_low`, `tcg_mid` e `raw_check`. Nenhuma regra de margem mudou.

## 0.5.2 — 2026-12-22 — revisão: set errado, variante errada e falhas silenciosas

**Preço errado (falso positivo / carta perdida):**
- **Set irmão**: "Pokemon Base Set 2 - Base" era lido como *Base Set* (mesmo nº 4 = Charizard
  do set mais caro); Rising Rivals, Supreme Victors e Arceus viravam *Platinum*; Unleashed,
  Undaunted, Triumphant e Call of Legends viravam *HeartGold SoulSilver*; subsets (Trainer
  Gallery, Shiny Vault, Radiant/Classic Collection, Galarian Gallery) viravam o set-pai.
- **Caminho do catálogo de outro set**: "Platinum" → Arceus, "HeartGold SoulSilver" →
  Unleashed, "SWSH12: Silver Tempest" → Trainer Gallery. Trocados pelos endereços vistos em
  busca na web, marcados `provisional` (ainda não abertos ao vivo; `validate-slugs` confirma).
- **Guarda da página 1**: em todo scan, se menos de 80% da primeira página for do próprio set, o
  caminho é recusado; tenta o alternativo (`alt_slugs`) ou conta o set como não varrido. Carta
  de outro set na mesma vitrine é pulada, nunca comparada com o preço deste.
- **Slabs cortados no meio**: o fim do set era decidido pelo id da CARTA; uma página só com
  cartas já vistas em outra nota parecia repetida e os slabs mais baratos não eram lidos.
- **Número com versão** ("#111.1" vira "/1111/" no endereço): a carta não era identificada.
  Versão especial ("Pokemon League", "#49.2") → `versão-especial(…)`, MATCH_REVIEW.
- **Mesmo número, outro nome** (Leafeon × Flareon) saía com confiança 0.95 → agora MATCH_REVIEW.
- **151 nunca era varrido em inglês**: o caminho do catálogo (`sv2a`) é a edição japonesa.
  Trocado pelo da edição inglesa (`provisional`); o japonês só abre com `--languages ja|ko`.
  Set em que nenhuma carta está no idioma pedido agora aparece no funil.
- **Vendas japonesas na referência inglesa**: títulos com "JP", "JPN", "Japan", "KR"… passavam
  pelo filtro de idioma. "Pristine CGC 10" entrava na cesta do CGC 10 Gem Mint.
- Carta em holandês, russo ou polonês não é mais tratada como inglesa.
- "Non-Holo" era lido como holo. A plausibilidade raw passou a ignorar lotes.
- **Mesmo número, variante diferente** ("Eevee" × "Eevee (Master Ball Pattern)"): empate de
  nome pegava a primeira da lista. Indecidível → referência mais barata + MATCH_REVIEW.
- `impressão≠ref(…)`: oferta e referência raw de impressões diferentes (1st edition, reverse,
  shadowless, cosmos, staff, jumbo…) → MATCH_REVIEW em vez de OK.
- **Slab/LP reverse, 1st e shadowless**: vendas lidas na página PRÓPRIA da variante no
  PriceCharting (Charmander 9 reverse PSA 10: 1 venda → 21 vendas).
- Slab de carta sem preço solto no TCGplayer deixou de ser descartado.

**Falha que parecia sucesso:** desafio do Cloudflare não resolvido contava como "set sem
cartas"; página que não carrega ganha 1 nova tentativa e depois conta como set incompleto; 3
sets bloqueados seguidos saem com código 2; fonte de preço fora do ar grava `_latest` vazio
(antes o resultado do run anterior ficava no lugar); sets sem fonte de preço, nomes de set
desconhecidos, set com vitrine vazia e run parado no meio aparecem no funil/cobertura.

**Entrega:** colunas `Desconto%` → `Margem venda %` e `ROI bruto%` → `ROI aquisição %` (só o
nome; conta, corte e chaves do JSON iguais).

## 0.5.1 — 2026-12-01 — backport do resolvedor do PriceCharting (8 correções do scanner eBay)

O `pc_sales.py` do scanner eBay é um port deste módulo (feito no commit `dd952ba`).
Depois do port, oito bugs foram achados e corrigidos lá — todos verificados por
sondagem real do `pricecharting.com` — e nunca tinham voltado para cá. Voltam agora,
cada um com teste. Efeito prático: menos carta "sem página" no PriceCharting (referência
de slab e link `[referência]`) e mediana mais limpa.

**Comparabilidade das vendas (mediana de slab / LP):**

- `BGS 10 Black Kyurem EX` (nota ANTES do nome) era lido como Black Label — o "black"
  do NOME da carta ia para a cesta de etiqueta preta, ~5x mais cara. A regex só
  protegia a ordem inversa.
- `_ANY_GRADE_RE` não conhecia **GMA, HGA, AGS, KSA, RCG, CSG**: um título que citava
  duas notas parecia citar só uma, e um slab dessas casas passava por carta solta em
  `lp_sales`.
- **Lote/bundle/playset/booster/selado/coleção/"escolha"/"set of"/x10** entravam nas
  medianas e as puxavam para baixo (`_NOISE_SALE_RE`, em `comparable_sales` **e** em
  `lp_sales`). `pack fresh` é condição, não produto: segue valendo.

**Resolução da página da carta (nome + número + set):**

- Slug percent-encoded: `team-rocket%27s-mewtwo-ex-231` nunca casava o apóstrofo do
  nome — toda carta "de dono" de Destined Rivals ficava sem página.
- `console_matches` tolera `vs`, `&` e palavras coladas: `team-magma-&-team-aqua` e
  `fire-red-&-leaf-green`. Continua rejeitando idioma/edição diferentes
  (`japanese-base-set` e `base-set-2` não casam `Base Set`).
- `pc_console_label`: prefixo de série com hífen (`SM - Unbroken Bonds`) e os
  **"Base Set" de série**, que o PC arquiva com o nome da SÉRIE (`SM Base Set` →
  `pokemon-sun-&-moon`).
- **O prefixo de letras faz parte do número**: `SV49`, `TG23`, `H29`, `AR1`, `SL10`
  (o slug é `charizard-gx-sv49`). Antes virava `49` e casava a carta errada — Hidden
  Fates tem Charizard GX #9 **e** #SV49. Subconjuntos (Shiny Vault, Trainer Gallery,
  Classic Collection, Galarian Gallery, Radiant Collection) ficam no console do set-PAI.
- **Grafias do PC**: `gold`/`prime`/`e4` opcionais, `mega` == `M`, `lv-x`/`lvx`/`Lv.X`
  o mesmo token, Tag Team com ordem invertida (só quando o nome tem `&`), nome com
  parêntese sem fechar e número colado no hífen (`Mimikyu -160/091`), e 2ª tentativa
  sem o prefixo de dono (`kyogre-3` para `Team Aqua's Kyogre`) — sempre no MESMO
  console e MESMO número.

**Adaptação ao catálogo desta COMC** (o do eBay não tem esses sets): "Collection" é
NOME DE SET em quatro sets daqui — Legendary Collection (2002), Generations e Legendary
Treasures: Radiant Collection, Celebrations: Classic Collection. A regra de ruído
importada cortava "collection" cru e deixava esses quatro sets sem referência nenhuma;
agora "collection" só é ruído quando não vem depois de "legendary", "radiant" ou
"classic". Lote de verdade ("collection lot of 50", "collection bundle") continua fora.

**Dois achados do code review desta versão** (não existem no scanner eBay — vale portar
para lá):

- O lookahead que consertou o falso positivo do Black Label criou um falso negativo na
  direção perigosa: uma Black Label de verdade escrita sem "Label" e sem hífen
  ("Charizard BGS 10 Black Base Set 4/102") caía na cesta do **BGS 10 comum** e inflava
  a mediana (reproduzido: [1500, 1400] virava [1500, 1400, 90000]). Como "BGS 10 Black
  X" é genuinamente ambíguo — X tanto pode ser o nome da carta quanto o resto do título
  de uma etiqueta preta — e essa função não recebe o nome da carta, o ambíguo agora não
  entra em cesta **nenhuma**, mesma política do título que cita duas notas.
- `_OWNER_PREFIX` só casava um token antes do "'s", então "Lt. Surge's Electabuzz"
  (Gym Heroes/Challenge, ambos no catálogo) não ganhava a 2ª tentativa do fallback.

Junto: `_product_page` repetia a busca inteira em vez de chamar `_product_path`, então
toda melhoria de match valia só para o link e nunca para slab/LP. Agora é uma resolução só.

384 testes (offline, fixtures reais).
## 0.5.0 — 2026-11-16 — modo grading (carta solta NM como candidata a graduar)

Pedido do operador (2026-11-16): na COMC a melhor chance de ganho é achar carta solta
em bom estado e mandar graduar — teto de US$100 por carta, sem piso de preço, e o preço
não é o único filtro (Pokémon desejado, pouca oferta, muita procura).

- **`scan --grading`** (+ `--grader PSA|CGC`, `--grading-cost`): só a passada de cartas
  soltas NM; o crivo de desconto sai e entra a conta da graduação
  (`comc_scanner/grading_mode.py`): custo total = COMC + graduar; `Empate%` = chance
  mínima de nota máxima para a conta fechar; valor esperado = taxa10 × nota máxima +
  taxa9 × 2ª nota + resto × valor cru − custo. Pontos 0–100 (Pokémon, escassez, procura,
  economia; escassez/procura com as faixas do `pokemon-longterm-outlook`) ordenam a
  tabela. Piso US$0 e teto US$100 por padrão neste modo (`--min-price`/`--max-price`
  explícitos vencem). Resultado em arquivo próprio:
  `results/comc_deals_grading_<escopo>_latest.json`.
- **Censo e volume do PriceCharting** (`parse_pop_report`,
  `parse_psa10_sales_per_month`, portados do outlook) e **página da variante exata**
  (`choose_variant_path`, `grading_snapshot`): reverse, 1st edition e shadowless têm
  página, censo e vendas próprios; a carta comum nunca empresta censo a uma reverse.
- **Entrega**: `comc_summary.py` reconhece o JSON do modo (`mode: "grading"`) e gera a
  tabela própria (`reporter.render_grading_table`), dois baldes (OK / MATCH_REVIEW) e o
  rodapé com as hipóteses. Motivos de revisão novos: `cru:mid|low`, `censo: …`,
  `censo-CGC-aproximado`, `VE<0`, `retorno-extremo(≥300%)`.
- **Correção que também muda o scan de arbitragem**: `clean_set_name` passa a tirar o
  marcador de era com hífen (`XY - Evolutions` → `Evolutions`, `SM - Team Up` →
  `Team Up`). Antes, nenhuma carta dos sets `XY - …`/`SM - …` casava página no
  PriceCharting: slabs desses sets saíam sempre "sem referência", LP sem referência e o
  link `[referência]` caía no TCGplayer. Agora eles ganham referência — a guarda de set
  continua bidirecional (console == set, nada de tiragem japonesa).
- **Prova (2026-11-16, referências ao vivo)**: 13 anúncios NM de Evolutions reverse
  (preços lidos na COMC no dia) → 11 OK, 1 revisão, 1 acima do teto; página salva de
  Evolving Skies (96 anúncios, captura de 2026-09-02) → 30 candidatas, 17 "nota máxima
  não paga o custo", 23 sem venda comparável, ~4 min.
- **Pendências conhecidas**: censo diário via GemRate (hoje só no outlook; a fonte
  devolve 403 fora do PC do operador); `XY Base Set`, `SM Base Set`, `Pokemon GO` e
  subsets ainda sem página por nome; vendas da própria COMC ("4 year sales") não
  entram na procura; rota CGC sempre em revisão (censo sem 9.5/Pristine).
- **Validação**: 366 testes offline (59 novos em `tests/test_grading_mode.py`, com
  duas páginas reais do PriceCharting de 2026-11-16).

## 0.4.4 — 2026-09-11 — filtros personalizados + guardas de plausibilidade

Parecer do operador (2026-09-06) sobre o PR #25 (fechado como obsoleto): sinalizar, nunca
substituir o preço.
- **Filtros personalizados**: seleção exata por set, idioma, condição e par
  certificadora+nota (`--sets`, `--languages`, `--conditions`, `--grades`). Idiomas
  não ingleses são preservados como descoberta sem preço até existir referência de
  vendas do mesmo idioma; nunca usam TCGplayer inglês. CGC Gem/Pristine e BGS
  comum/Black Label permanecem subcategorias distintas.
- **Plausibilidade raw NM**: `pricecharting_client.ungraded_sales` + `raw_plausibility`
  (mediana de ≥3 vendas de carta SOLTA, qualquer condição, sem nota, mesma variante, ≤365 d).
  NÃO é referência financeira (mistura NM/LP/MP). O pipeline a guarda em `raw_sales_*`
  (JSON) para cartas soltas aprovadas cujo link já resolveu a página do PC (+1 request
  cacheado); `classify_row` marca `TCG÷vendas-raw(m)` quando o TCGplayer market diverge
  >40% (`RAW_SALES_DEVIATION_MAX`). Funil: `raw_plausibility_ok|missing|error`.
  `RAW_PLAUSIBILITY=0` desliga. Motivação: Charizard 4/102 market US$868 vs vendas US$329.
- **Desconto extremo**: `EXTREME_DISCOUNT_PERCENT` (default 60; 0 desliga) → motivo
  `desconto-extremo(≥N%)` em `classify_row` — a linha vai para MATCH_REVIEW, nunca é
  descartada. O valor do run é gravado no JSON e reusado pela entrega.
- Docs: README (12 grupos, não 4), CLAUDE.md/skill/reporter/pipeline sem menções a EX-NM
  precificada (política 2026-09-06), contagem de testes.
- **Validação**: 307 testes offline; títulos de vendas raw em todos os idiomas
  estrangeiros suportados e slabs apenas identificados pela certificadora são excluídos
  da plausibilidade inglesa.

## 0.4.3 — 2026-09-02 — link [referência] das cartas soltas = página do PriceCharting

- Decisão do operador: o link `[referência]` de raw NM/EX-NM passa a ser a página exata da carta no PriceCharting (vendas eBay, gráfico, PSA 10/9); o PREÇO continua o TCGplayer market. Só para deals aprovados (1-2 requests cada); sem página/erro → link do TCGplayer (`pc_link_missing`/`pc_link_error` no funil).
## 0.4.2 — 2026-09-02 — preço do tile vizinho (leilão eBay) + browser fechado aborta o run

- **Bug de alinhamento no parser da COMC**: um tile de leilão eBay promovido (link
  `/Promotions/eBay_Auction/…`, "3d left") não tem link `/Cards/`; o parser roubava o
  link-imagem do tile seguinte e colava nele o preço do leilão (Sylveon VMAX PSA 10 a
  US$15,50 em vez de US$341,10 — falso "83%" no diagnóstico). Agora o link próprio só é
  aceito ANTES do `listprice` e tiles `auctionItem` são descartados. Fixture real nova
  `comc_graded_evs_auction_capture.html`.
- **Chrome/contexto fechado** durante o scan vira `ComcAccessError` (run aborta com
  `comc_errors`), em vez de "varrer" os sets restantes com 0 listagens.
- Todo scan anterior a esta versão pode conter preços trocados em tiles vizinhos de
  leilões: re-rodar.

## 0.4.1 — 2026-09-02 — catálogo 2004–2023 (grupos 5–12) + `validate-slugs` por pertencimento ao set

### PR B — catálogo (regras do operador)
- **Grupos 5–12** em `groups.py`: EX 2004-05 · EX 2006-07 + DP 2007 · DP/Platinum 2008-10 ·
  HGSS + BW 2010-13 · XY 2014-16 · SM 2017-19 · SWSH 2020-21 · SWSH 2022 + Pokémon GO +
  Crown Zenith. `--group 1-12|all`; `list-groups` e a skill listam todos.
- **Catálogo**: 95 sets 2004-2023 (85 sets principais + 10 subsets com grupo tcgcsv próprio: Trainer Gallery ×4, Shiny Vault ×2, Radiant Collection ×2, Classic Collection, Galarian Gallery) validados ao vivo (página 1 raw + slabs) com o path
  ASCII exato da COMC (`<ano>/Pokemon_<Série>_-_<Set>_-_Base`, descoberto pelas URLs das
  listagens). Sem slug COMC (ficam fora, listados aqui): **EX Battle Stadium** e **Champion's Path**. Fora do escopo 2004-2022: SV01 Scarlet & Violet Base Set (2023).
- **`validate-slugs` só valida se ≥80% da página 1 for do próprio set** (`page1_own_share`):
  slug com acento (`Pokémon_…`) ou inexistente cai na categoria-pai da COMC (ano inteiro) e
  mistura sets — 57 dos 85 candidatos iniciais caíram nisso. `_set_key` mantém as
  palavras de série quando o nome só tem elas ("XY Base Set").
- `build_browse_url` percent-encoda o path como a COMC (hex minúsculo, sem re-encodar).

## 0.4.0 — 2026-09-02 — comparáveis EXATOS (mediana de vendas), raw LP com referência LP, sensibilidade

### Regras do operador (PR A — mecanismo)
- **Slab: referência = mediana de vendas concluídas** da MESMA carta, variante, idioma,
  certificadora, nota e subcategoria (BGS 10 Black ≠ BGS 10; CGC 10 Pristine ≠ Gem Mint;
  TAG 10 ≠ TAG 9.5). Colunas do PriceCharting (mesmo "PSA 10") e buckets genéricos
  NUNCA geram referência; a coluna exata só entra como sanidade (`coluna÷vendas`).
  Janelas: ≥3 vendas/180 d = OK; ≥3 só em 365 d = OK + `baixa-liquidez(365d)`;
  1–2 vendas = `MATCH_REVIEW · vendas<3`; 0 = sem referência (`slab_no_reference`).
- **Allowlist de slabs**: PSA 8/9/10, CGC 9/9.5/10 Gem/10 Pristine, BGS 9/9.5/10/10 Black
  Label, SGC 9/9.5/10, TAG 9.5/10. Todas as tabelas de vendas da página são lidas
  (dedupe por id de venda); tokens de variante (reverse, 1st, shadowless, promo…) têm
  de coincidir exatamente — nunca associação aproximada.
- **Raw**: WotC ≤2003 NM/EX-NM (`ERA_VINTAGE_MAX_YEAR=2003`); 2004+ só NM. **LP** entra
  só com referência LP (≥3 vendas "LP"/"Lightly Played", sem nota/outra condição), após
  o pré-filtro seguro `preço ≤ ref NM × (1 − desconto mín.)`; nunca LP vs NM
  (`LP_WITH_REFERENCE`; contadores `lp_prefilter`, `lp_no_reference`, `lp_pc_error`).
- **Nomes**: `Lucro$` → `Spread$` (ref − COMC, bruto) e `ROI%` → `ROI bruto%`; JSON
  `profit_abs` → `spread_abs` (+ `ref_liquidity`, `ref_window_days`, `ref_column_price`).
- **`comc_summary.py --sensitivity 10,15,20`**: tabela de contagens por limiar; ≥20% =
  candidato comercial; 15–19,99% e 10–14,99% = diagnóstico, NÃO oportunidade.
  Diagnóstico do operador: `scan --group all --min-price 5 --min-discount 10`.
- Teste de regressão: páginas iniciais só japonesas não interrompem a busca das
  inglesas; `--max-english` conta só inglesas válidas. Fixture real nova do PriceCharting
  (Charizard 4/102 Base Set, 375 vendas).

## 0.3.0 — 2026-09-02 — scanner ÚNICO (raw NM + slabs, Pokémon icônicos, 20%)

### Consolidação (spec do operador `scanner_comc.md`)
- **Um só subcomando `scan`** (`--group 1-4|all` ou `--sets`). Removidos `targeted`,
  `run`, `once`, `broad`, `dry-run`, `refresh-prices`, `parse-file`, o transporte
  Firecrawl (`firecrawl_client.py`, workflow `scan.yml`) e o push Google Sheets.
- **Sem estado de dias anteriores**: cursores de retomada apagados; snapshot tcgcsv
  sempre re-baixado; cache PriceCharting por dia. Cada run começa do zero.
- **Slabs**: 2ª passada por set com `aGraded`; parse de `/Graded/<grader>/<nota>` +
  título `[CGC 10 Pristine]` (`grading.py`); allowlist PSA 10/9, BGS 10/9.5,
  TAG 10/9.5, CGC 10 Pristine (`GRADED_ALLOW`). Referência de slab =
  **PriceCharting por nota** (`pricecharting_client.py`, portado do eBay/CT) —
  nunca comparado com preço raw; nota sem coluna exata = proxy sinalizado.
- **Pokémon icônicos**: `comc_scanner/iconic_pokemon.csv` (top-100 do operador,
  rank + score) + `iconic.py` (match por palavra inteira). `--all-pokemon` desliga.
- **Desconto mínimo 20%** (`MIN_DISCOUNT_PERCENT`, inteiro; `--min-discount`),
  fórmula `(ref − COMC)/ref`. Raw só condição **NM exata** (EX-NM deixou de passar).
- **Ranking** (`ranking.py`): ROI → desconto % → lucro US$ → rank do Pokémon.
- **Status** `OK` / `MATCH_REVIEW` (confiança <0.90, preço mid/low, proxy) gravado
  no JSON; `classify_row` é a fonte única (reporter + comc_summary).
- **Funil** (spec §13) contado por etapa e impresso no fim + cabeçalho da entrega.
- Tabela: `# | Desconto% | ROI% | COMC$ | Ref$ | Lucro$ | Pokémon | Carta | Set |
  Tipo | Ref | Conf | Status | Links` (`[oferta] · [referência]`; referência do slab
  aponta pro PriceCharting).
- **Ajustes pós-revisão do operador**: condição por era (WotC aceita `EX-NM`);
  colunas `TAG 10`/`ACE 10` lidas do PriceCharting (TAG 10 = referência exata);
  BGS/TAG 9.5 = mediana de ≥3 vendas concluídas da mesma certificadora+nota
  (`PC vendas BGS 9.5 (n=…)`), senão bucket "Grade 9.5" só para triagem
  (`MATCH_REVIEW`); `--sets` por igualdade exata; `--max-price` (teto antes do
  PriceCharting) e `--max-english` (corte por listagens inglesas, não brutas).
- **Revisões adversariais (2 lentes) aplicadas**: "Grade 9" também é bucket genérico
  (PSA 9 → mediana de vendas, senão triagem); venda comparável exige título com UMA só
  nota e ≤180 dias; `PcError` separa erro de fonte de "sem venda" (contador próprio,
  breaker após 5 falhas, página de bloqueio nunca cacheada); sanidade coluna×vendas
  (`ref÷vendas`); erro de listagem pulado e contado; flush garantido em `finally`;
  `--group all` tolera grupo quebrado; `funnel_lines` mostra contadores desconhecidos.
- **Pós-primeiro panorama (operador, 2026-09-02)**: funil conta `dedup_dropped` e rotula
  OK/MATCH_REVIEW como "antes da dedupe" (funil bate com a tabela); rótulo da condição
  vira "fora do permitido (moderno NM; WotC NM/EX-NM)"; coluna exata do PriceCharting
  sem NENHUMA venda recente da mesma nota → `MATCH_REVIEW · sem-vendas-recentes`.
- Fixtures reais novas: `comc_graded_151_capture.html`, `comc_graded_base_capture.html`,
  `pc_product_charizard_ex_151.html`, `pc_search_charizard_ex_151.html`. 136 testes.

## 0.2.0 — 2026-06-17

### Entrega canônica de resultados (tabela no chat com links verificáveis)
- `reporter.render_markdown` agora inclui **duas** colunas de link clicável por
  linha: `Oferta` = `[oferta](url COMC)` (já existia) e **`Referência` =
  `[referência](url TCGPlayer)`** (novo — o `tcg_url` já estava no `as_row()`, mas
  só ia para o CSV/JSON; agora viaja na tabela do chat para o operador conferir o
  preço de referência).
- Nova coluna **`Flag`**: marca `validar` quando a confiança do match está abaixo
  de `0.90` (constante `TRUST_CONFIDENCE`) — linhas suspeitas ficam **sinalizadas
  e visíveis**, nunca escondidas. Casa com a regra "mostrar todos os deals".
- `tests/test_reporter.py` (5 testes) trava o formato canônico: links de oferta e
  referência, `Card` = nome + número, e a flag `validar` para baixa confiança.
- **README.md**: seção "Entrega dos resultados" reescrita como **FORMATO CANÔNICO —
  OBRIGATÓRIO**, com a tabela de colunas e a regra "tabela no chat, nunca arquivo,
  sempre via `render_markdown`, todas as linhas".
- **CLAUDE.md** (novo): canal cross-env de "como rodar + como entregar" para
  qualquer sessão (inclui Claude Code da nuvem que só clona o GitHub). Linguagem
  acessível para operador não-programador.

## 0.1.0
- Versão inicial (PR #1): scanner COMC → TCGPlayer, tese value-buy, 28 sets
  validados, transporte Playwright headful grátis + Firecrawl, suíte offline.
