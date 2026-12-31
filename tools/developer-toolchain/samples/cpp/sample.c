#include <stdio.h>

int main(void) {
    const char *product = "CZ";
    if (product[0] != 'C' || product[1] != 'Z') return 1;
    puts("CZ C sample passed");
    return 0;
}
