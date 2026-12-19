"""Depacketizer H.264/AVC sobre RTP (RFC 6184, packetization-mode 0 e 1).

Usado pelo perfil RTSP padrao (cameras Xiongmai/XMEye), que podem mandar
H.264 em vez de H.265:
  - tipo 1..23: NAL unit unico
  - tipo 24   : STAP-A (varios NALs num pacote)
  - tipo 28   : FU-A (NAL fragmentado)
STAP-B, MTAP e FU-B (modo intercalado) sao ignorados.

A delimitacao do access unit (marker ou troca de timestamp) e a mesma do
HEVC, entao herda o on_rtp_payload de la.
"""

import logging

from .hevc import HevcDepacketizer

_log = logging.getLogger("cameras")


class H264Depacketizer(HevcDepacketizer):
    PARAM_TYPES = (7, 8)  # SPS, PPS

    def _add_nal(self, nal):
        """Guarda o NAL no AU, separando blocos Annex-B embutidos.

        Algumas cameras Yoosee/GW mandam o keyframe inteiro (SPS+PPS+IDR com
        start codes 00 00 01 entre eles) como UM so FU-A rotulado como tipo 7.
        Um NAL valido nunca tem 00 00 01 dentro (o encoder insere o byte 03),
        entao a presenca dele indica NALs concatenados.
        """
        if b"\x00\x00\x01" not in nal[1:]:
            if len(nal) > 2000 and (nal[0] & 0x1F) in (7, 8) and not getattr(self, "_warned_big", False):
                # SPS/PPS gigante sem start code: formato desconhecido, registra p/ analise
                self._warned_big = True
                _log.info("NAL tipo %d com %d bytes sem start code; inicio=%s", nal[0] & 0x1F,
                          len(nal), bytes(nal[:96]).hex(" "))
            self._au.append(bytes(nal))
            return
        parts, i = [], 0
        while True:
            j = nal.find(b"\x00\x00\x01", i + 1 if i else 1)
            if j < 0:
                parts.append(nal[i:])
                break
            parts.append(nal[i:j])
            i = j + 3
        for p in parts:
            p = bytes(p)
            # o zero extra do start code de 4 bytes sobra no fim do NAL anterior
            if p.endswith(b"\x00") and p is not parts[-1]:
                p = p[:-1]
            if p:
                self._au.append(p)

    def _accumulate(self, payload, ts):
        n = len(payload)
        t = payload[0] & 0x1F
        self._au_ts = ts

        if 1 <= t <= 23:
            self._add_nal(payload)
        elif t == 24:  # STAP-A: header[0], depois [size16][NAL]...
            i = 1
            while i + 2 <= n:
                l = (payload[i] << 8) | payload[i + 1]
                i += 2
                if l == 0 or i + l > n:
                    break
                self._add_nal(payload[i:i + l])
                i += l
        elif t == 28:  # FU-A: indicator[0], FU header[1], dados de [2]
            fu = payload[1]
            if fu & 0x80:  # start
                self._fubuf = bytearray([(payload[0] & 0xE0) | (fu & 0x1F)])
            elif not self._fubuf:
                return  # fragmento sem o inicio (pacote perdido): descarta
            self._fubuf += payload[2:]
            if fu & 0x40:  # end
                self._add_nal(bytes(self._fubuf))
                self._fubuf = bytearray()

    @staticmethod
    def nal_type(nal):
        return nal[0] & 0x1F if nal else -1

    @staticmethod
    def is_keyframe(nals):
        return any(n and (n[0] & 0x1F) == 5 for n in nals)
