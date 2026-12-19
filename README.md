# Câmeras — grade ao vivo (1 a 10), gravação, movimento e PTZ

Versão 9 (2026-12-19): pronto para gerar o executável (`gerar_exe.bat`, com ícone) e publicado
no GitHub. O PTZ dessa câmera anda **um passo por comando** no firmware — contínuo, absoluto e
relativo andam igual, em passinhos (testado na câmera real). O que funciona é repetir o comando
rápido, passo atrás de passo: a v6 passou a repetir a cada 0,18 s e a v8 apertou para **0,10 s**,
sem esperar a resposta de cada comando. A velocidade enviada muda o tamanho do passo: as opções
vão de **Fraca 0,5** a **Máxima 16,0** (0,5 / 1,0 / 2,0 / 4,0 / Turbo 8,0 / Máxima 16,0). Na
câmera real, 4,0 ficou muito, muito melhor que antes, mas ainda abaixo do aplicativo oficial;
8,0 e 16,0 entraram na v8 para testar qual gira mais rápido sem pular demais nem passar do ponto
(no Seguir pessoa, perto do centro a velocidade cai para uma fração da escolhida).
Áudio: lei A-law/μ-law conferida pela suavidade do sinal (payload type trocado gera ruído áspero),
taxa pelo tamanho mediano do pacote, pacotes duplicados/fora de ordem descartados, passa-altas +
gate de chiado + ganho contido, buffer de jitter sem truncar pacote. Vídeo: quadro com pacote
perdido é descartado até o próximo keyframe em vez de virar borrão no decoder.
(Versão 2: gravação contínua única, imagem multithread/escala suave, AAC 16 kHz/64 kbps.)

Base: YooFree (GPL-3.0). Reaproveita descoberta, RTSP/DVRIP e player.

    iniciar.bat            (Windows: cria o ambiente, instala e abre)
    python3 main.py        (qualquer sistema, após pip install -r requirements.txt)

## Primeira vez
1. O app abre a janela **Conectar nova câmera**: *Procurar câmeras na rede*, clique na câmera,
   dê um nome, (senha se pedir), *Testar conexão* e *Adicionar à grade*.
2. Nas próximas vezes o app **abre e conecta sozinho** nas câmeras salvas (as 1ª..10ª, em sequência).
   Senhas ficam no cofre do sistema (Credential Manager no Windows), nunca no arquivo.

## Na grade
- **● REC**: grava a câmera em `Vídeos\Cameras\<nome>\<data>\` — vídeo sem recodificar (H.264/H.265) **e áudio
  (AAC mono)**, sincronizados. O áudio é gravado mesmo com o botão 🔊 desligado. O botão mostra `🔊` quando a
  gravação leva áudio e `(só vídeo)` quando a câmera não está mandando. Pacotes de áudio perdidos viram
  silêncio (o som não sai do lugar). A gravação por movimento também leva o áudio dos segundos anteriores.
- **Mov.**: grava sozinho quando há movimento (com ~alguns segundos antes do evento) e para só depois de 20 s sem movimento (um vídeo contínuo, sem fragmentos).
  A detecção é por software (compara a imagem), funciona com qualquer câmera.
  Sensibilidade em ⋯ > Sensibilidade ao movimento. Borda vermelha + "MOV" no quadro.
- **PTZ**: setas por câmera (tipo Yoosee). O modo de movimento fica em ⋯ > **Modo de movimento do PTZ**:
  **RTSP rápido** (padrão; comando `ptzCmd` da própria Yoosee repetido enquanto segura/seguir — o ONVIF
  dessas câmeras anda em passinhos, como documentam os projetos PTZ-YALL/yooseeptz), **ONVIF absoluto**,
  **ONVIF relativo** e **ONVIF contínuo**. Se um modo andar picotado na sua câmera, teste o próximo na
  hora, sem nova versão. O texto ao lado das setas diz qual está em uso.
  Se o ONVIF pedir login: ⋯ > Alterar senha (a senha vai para o cofre do sistema). Cada toque dura o **Passo** escolhido (curto 0,6 s … bem longo 4 s);
  segurar repete o comando a cada 0,10 s (passo atrás de passo, que é como esse firmware gira) e soltar para.
  A **Velocidade** ao lado das setas (0,5 a 16,0) muda o tamanho do passo. Câmera de cabeça para baixo: ⋯ > Inverter setas.
- Duplo clique no quadro (ou ⋯ > Ampliar) amplia; Esc volta. ⋯ também: renomear, senha, reconectar, remover.
- **🔍 Reencontrar câmeras**: se o IP mudou, procura de novo (por MAC/serial; sem isso pergunta antes).
  Dica: reserve o IP da câmera no roteador.
- Arquivos de gravação são MP4 fragmentado: se o PC desligar, o que foi gravado até ali continua tocando.
- Limite de espaço: para de gravar com menos de 500 MB livres. Arquivos de até 10 min.

## Áudio
Botão **🔊 Áudio** em cada câmera Yoosee (só uma toca por vez). Usa a mesma negociação do app Android do
YooFree: pede a trilha `/track2` e, se a câmera fechar a conexão nesse pedido, refaz só o vídeo; o G.711
(A-law/μ-law, 8 ou 16 kHz) também é aceito quando vem misturado no canal do vídeo. A gravação também leva o áudio (veja acima).

## Qualidade da imagem
O stream é o principal (`onvif1`). A imagem é reduzida com filtro de área (mais nítido) e, quando uma
câmera está sozinha na tela (1 câmera ou ampliada com duplo clique), é decodificada no tamanho original.
O tamanho aparece ao lado de "Ao vivo" (ex.: 1920×1080).

## Seguir pessoa
Botão **👤 Seguir**: detecta pessoas (YOLOX-Nano, offline, em `models/`) e gira a câmera em
direção à pessoa repetindo o comando rápido, reajustando direção e velocidade a cada detecção (desacelera perto do
centro), até centralizar. Mantém a mesma pessoa pela cor
da roupa, para no fim do giro (ou se a câmera não responde) e pausa quando você usa as setas. Os
retângulos aparecem na imagem (verde = alvo). Se girar para o lado errado: ⋯ > Inverter setas.

## Diagnóstico de uma câmera
Botão **🩺 Diagnóstico da câmera** (barra de cima): *Diagnóstico completo* faz a sondagem RTSP/ONVIF e a
varredura de todas as portas da câmera (só rede local), copia o resultado e salva `diagnostico_<ip>.txt`.

## Câmeras que não funcionam / marcas novas
**Conectar nova câmera** tem o botão **Sondar câmera (RTSP + portas)**: pergunta à câmera o que ela
aceita (OPTIONS/DESCRIBE, portas, ONVIF), só leitura e sem senha. Tipo **RTSP por URL** serve para
câmeras de outras marcas (ex.: /stream1, /Streaming/Channels/101).
- 405 em tudo = RTSP desligado/inexistente na câmera.
- Senha recusada: o app NÃO repete (evita bloquear a conta); use ⋯ > Alterar senha.

Registro: botão **📋 Registro** e arquivo `cameras.log` (sem senhas).

## PTZ da Yoosee (referências)
Formato baseado em projetos públicos de Yoosee: gist `raspiduino/549803f87bc593c726e55d79eb987b2c`
(ptz.py), `carvalr/PTZ-YALL`, `victorbillyph/Yoosee-camera-documentation`. Pontos de atenção:
a câmera precisa ter usuário/senha definidos (e, em algumas, "conexão NVR" ligada no app Yoosee);
cada comando move só um pouco, então o app repete enquanto você segura a seta; na Yoosee o `Stop`
normalmente não recebe resposta. Em **⋯ > Endereço ONVIF do PTZ** dá para fixar `deviceio_service`
ou `ptz_service` se o automático não acertar. O **🩺 Diagnóstico** testa os dois (direita / esquerda).

## Gerar o executável (.exe)

Rode `gerar_exe.bat` no Windows. Ele instala as dependências e o PyInstaller, gera o ícone e
baixa o modelo de detecção de pessoa se faltarem, e gera
`dist\Cameras.exe`: um arquivo único, com ícone, sem precisar de Python para usar.
Se algo der errado, a janela fica aberta mostrando o erro.
As câmeras e senhas ficam salvas no computador de quem usa (configuração em
`%APPDATA%\Cameras`, senha no cofre do Windows), nunca dentro do .exe.
