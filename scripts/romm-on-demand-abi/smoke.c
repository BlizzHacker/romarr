/* Offline native engine lifecycle proof; deliberately no credentials or ROMs. */
#include <stdio.h>
#include <string.h>
#include <romm/romm.h>

int main(int argc, char **argv)
{
    romm_engine_t *engine = NULL;
    int connected = -1;
    if (argc != 2 || ROMM_ABI_VERSION != 1u || romm_abi_version() != 1u)
        return 1;
    const char *version = romm_version_string();
    if (version == NULL || strcmp(version, "1.1.0") != 0)
        return 2;
    if (romm_engine_create(argv[1], "[]", &engine) != ROMM_OK || engine == NULL)
        return 3;
    romm_result_t result = romm_engine_has_connection(engine, &connected);
    romm_engine_destroy(engine);
    if (result != ROMM_OK || connected != 0)
        return 4;
    puts("RomM-On-Demand 1.1.0 ABI 1: native link, create, offline state, destroy passed.");
    return 0;
}
