#pragma once
#include <string>

struct UpdateResult {
    std::string data, text;
};
// Advisory only: never wait for GitHub or fail a business command.
void check_update(bool machine) noexcept;
UpdateResult update_ytd(bool check, bool yes, bool machine);
