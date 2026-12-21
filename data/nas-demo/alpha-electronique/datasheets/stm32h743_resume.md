# Datasheet Résumé — STM32H743VI (Cortex-M7)

- Alimentation cœur (VCAP) : 1.2 V à 1.35 V selon mode VOS0/VOS1.
- Tension d'alimentation globale (VDD) : 1.62 V à 3.6 V (nominal 3.3 V).
- Fréquence horloge maximale : 480 MHz (VOS0, température jonction max 105 °C).
- Mémoire interne : 2 Mo Flash double banque, 1 Mo RAM totale (DTCM 128 Ko, AXI SRAM 512 Ko).
- Température industrielle de fonctionnement : -40 °C à +85 °C (version VI6).
- Découplage recommandé : 100 nF X7R au plus près de chaque broche VDD + 4.7 µF global.
- Protection ESD interne : HBM 2000 V, CDM 500 V.
- Interfaces critiques : 2x CAN-FD, 3x SPI jusqu'à 150 MHz, Ethernet MAC RMII, FMC.

## Contrainte Firmware Temps Réel
Toute routine d'interruption (ISR) SPI ou CAN-FD doit rester sous 8 µs sans allocation dynamique (`malloc` interdit). Utiliser exclusivement des buffers DMA statiques alignés sur 32 octets (`__attribute__((aligned(32)))`) pour la cohérence du cache D-Cache.
