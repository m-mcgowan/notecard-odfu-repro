#pragma once
// Splits the PC -> Notecard byte stream into "forward to the Notecard" and
// "a bridge query". A line that starts with '#' is never valid Notecard input,
// so the bridge claims those lines; every other byte passes through unchanged,
// in order, with no added latency except inside a '#' line.

#include <cstddef>
#include <cstdint>
#include <cstring>

class LineFilter {
public:
    static constexpr size_t kMaxQuery = 32;

    enum class Result { Forward, Swallow, Query };

    // Feed one byte. Forward: send `b` to the Notecard. Swallow: drop it (part
    // of a '#' line). Query: a '#' line just ended; query() holds its text.
    Result feed(uint8_t b) {
        if (in_query_) {
            if (b == '\n') {
                query_[len_] = '\0';
                if (len_ > 0 && query_[len_ - 1] == '\r') query_[len_ - 1] = '\0';
                in_query_ = false;
                at_line_start_ = true;
                return Result::Query;
            }
            if (len_ < kMaxQuery) query_[len_++] = static_cast<char>(b);
            return Result::Swallow;
        }
        if (at_line_start_ && b == '#') {
            in_query_ = true;
            len_ = 0;
            query_[len_++] = '#';
            return Result::Swallow;
        }
        at_line_start_ = (b == '\n');
        return Result::Forward;
    }

    const char* query() const { return query_; }

private:
    bool at_line_start_ = true;
    bool in_query_ = false;
    size_t len_ = 0;
    char query_[kMaxQuery + 1] = {};
};
