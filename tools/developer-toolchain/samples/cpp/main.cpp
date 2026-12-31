#include <iostream>
#include <string>

int main() {
    const std::string product = "CZ";
    if (product != "CZ") return 1;
    std::cout << "CZ C++ sample passed" << std::endl;
    return 0;
}
