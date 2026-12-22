#include <curl/curl.h>
#include <fmt/core.h>

// fmt::println came in fmt 10.0.0 and curl_easy_header in libcurl 7.83.0, but conanfile.txt
// allows 9.0.0 and 7.80.0.
void show_type(CURL *handle) {
    curl_header *header = nullptr;
    if (curl_easy_header(handle, "Content-Type", 0, CURLH_HEADER, -1, &header) == CURLHE_OK) {
        fmt::println("{}", header->value);
    }
}
