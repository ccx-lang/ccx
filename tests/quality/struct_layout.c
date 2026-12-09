struct Byte {
    unsigned char value;
};

struct Header {
    char tag;
    short number;
    unsigned char end;
};

typedef struct {
    unsigned char tag[3];
    unsigned long long sequence;
    char end;
} PacketId;

union Payload {
    long value;
    struct Header header;
    unsigned char bytes[9];
};

struct Record {
    unsigned char tag;
    /* method declarations */
    _Bool enabled;
    struct Header headers[2];
    union Payload payload;
    const void *context;
    int (*callback)(int);
    PacketId id;
    volatile unsigned int flags;
    char end;
};

struct Envelope {
    unsigned char tag;
    struct Record records[2];
    short end;
};

struct LongFields {
    char tag;
    long value;
    unsigned long next;
    long long wide;
    void *address;
};

const unsigned int record_layout[] = {
    sizeof(struct Byte), _Alignof(struct Byte),
    __builtin_offsetof(struct Byte, value),
    sizeof(struct Header), _Alignof(struct Header),
    __builtin_offsetof(struct Header, tag),
    __builtin_offsetof(struct Header, number),
    __builtin_offsetof(struct Header, end),
    sizeof(PacketId), _Alignof(PacketId),
    __builtin_offsetof(PacketId, tag),
    __builtin_offsetof(PacketId, sequence),
    __builtin_offsetof(PacketId, end),
    sizeof(union Payload), _Alignof(union Payload),
    __builtin_offsetof(union Payload, value),
    __builtin_offsetof(union Payload, header),
    __builtin_offsetof(union Payload, bytes),
    sizeof(struct Record), _Alignof(struct Record),
    __builtin_offsetof(struct Record, tag),
    __builtin_offsetof(struct Record, enabled),
    __builtin_offsetof(struct Record, headers),
    __builtin_offsetof(struct Record, headers[1].number),
    __builtin_offsetof(struct Record, payload),
    __builtin_offsetof(struct Record, payload.header.number),
    __builtin_offsetof(struct Record, context),
    __builtin_offsetof(struct Record, callback),
    __builtin_offsetof(struct Record, id),
    __builtin_offsetof(struct Record, flags),
    __builtin_offsetof(struct Record, end),
    sizeof(struct Envelope), _Alignof(struct Envelope),
    __builtin_offsetof(struct Envelope, tag),
    __builtin_offsetof(struct Envelope, records),
    __builtin_offsetof(struct Envelope, records[1]),
    __builtin_offsetof(struct Envelope, records[1].id.sequence),
    __builtin_offsetof(struct Envelope, end),
    sizeof(struct Record[2]), _Alignof(struct Record[2]),
    sizeof(long), _Alignof(long), sizeof(long long), _Alignof(long long),
    sizeof(void *), _Alignof(void *),
    sizeof(struct LongFields), _Alignof(struct LongFields),
    __builtin_offsetof(struct LongFields, value),
    __builtin_offsetof(struct LongFields, next),
    __builtin_offsetof(struct LongFields, wide),
    __builtin_offsetof(struct LongFields, address),
    sizeof(2147483648L), sizeof(0x80000000L), sizeof(4294967296UL)
};
