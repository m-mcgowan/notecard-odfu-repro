#define DOCTEST_CONFIG_IMPLEMENT_WITH_MAIN
#include <doctest.h>

#include <string>
#include <vector>

#include "../../include/line_filter.h"

struct Out {
    std::string forwarded;
    std::vector<std::string> queries;
};

static Out run(const std::string& in) {
    LineFilter f;
    Out out;
    for (unsigned char c : in) {
        switch (f.feed(c)) {
            case LineFilter::Result::Forward: out.forwarded += static_cast<char>(c); break;
            case LineFilter::Result::Swallow: break;
            case LineFilter::Result::Query: out.queries.emplace_back(f.query()); break;
        }
    }
    return out;
}

TEST_CASE("Notecard requests pass through unchanged") {
    const std::string req = "{\"req\":\"card.version\",\"id\":1}\n{\"req\":\"hub.get\"}\n";
    auto out = run(req);
    CHECK(out.forwarded == req);
    CHECK(out.queries.empty());
}

TEST_CASE("a bare newline (resync) passes through") {
    CHECK(run("\n\n").forwarded == "\n\n");
}

TEST_CASE("a # line is claimed and answered, not forwarded") {
    auto out = run("#bridge?\n");
    CHECK(out.forwarded.empty());
    REQUIRE(out.queries.size() == 1);
    CHECK(out.queries[0] == "#bridge?");
}

TEST_CASE("CRLF query") {
    auto out = run("#bridge?\r\n");
    REQUIRE(out.queries.size() == 1);
    CHECK(out.queries[0] == "#bridge?");
}

TEST_CASE("a # inside a line is ordinary data") {
    const std::string req = "{\"req\":\"note.add\",\"body\":{\"s\":\"#1\"}}\n";
    CHECK(run(req).forwarded == req);
}

TEST_CASE("query between requests leaves the requests intact") {
    auto out = run("{\"req\":\"a\"}\n#bridge?\n{\"req\":\"b\"}\n");
    CHECK(out.forwarded == "{\"req\":\"a\"}\n{\"req\":\"b\"}\n");
    CHECK(out.queries.size() == 1);
}

TEST_CASE("an over-long # line is truncated, not overflowed") {
    auto out = run("#" + std::string(100, 'x') + "\n");
    REQUIRE(out.queries.size() == 1);
    CHECK(out.queries[0].size() == LineFilter::kMaxQuery);
    CHECK(out.forwarded.empty());
}
