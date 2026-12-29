#pragma once
#include <string>

struct UpdateResult {
    std::string data, text;
};
UpdateResult update_ytd(bool check, bool yes, bool machine);
