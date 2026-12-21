# Règles d'Audit Firmware C11 / MISRA-C (Alpha Électronique)

1. Interdiction stricte de `malloc`, `calloc`, `realloc`, `free` après initialisation (règle MISRA 21.3).
2. Toute variable partagée entre une ISR et la boucle principale doit être déclarée `volatile` et protégée par section critique ou opération atomique.
3. Vérifier systématiquement les bornes d'index avant accès tableau (prévention débordement de buffer).
4. Aucun timeout infini (`HAL_MAX_DELAY`) sur les bus I2C/SPI/UART en production : imposer un timeout explicite <= 50 ms avec reprise sur erreur.
5. Activer le watchdog indépendant (IWDG) avec période de 2 s et rafraîchissement depuis la tâche superviseur uniquement.
