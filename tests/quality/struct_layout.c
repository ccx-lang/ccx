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
    bool enabled;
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
    sizeof(struct Byte), alignof(struct Byte),
    offsetof(struct Byte, value),
    sizeof(struct Header), alignof(struct Header),
    offsetof(struct Header, tag),
    offsetof(struct Header, number),
    offsetof(struct Header, end),
    sizeof(PacketId), alignof(PacketId),
    offsetof(PacketId, tag),
    offsetof(PacketId, sequence),
    offsetof(PacketId, end),
    sizeof(union Payload), alignof(union Payload),
    offsetof(union Payload, value),
    offsetof(union Payload, header),
    offsetof(union Payload, bytes),
    sizeof(struct Record), alignof(struct Record),
    offsetof(struct Record, tag),
    offsetof(struct Record, enabled),
    offsetof(struct Record, headers),
    offsetof(struct Record, headers[1].number),
    offsetof(struct Record, payload),
    offsetof(struct Record, payload.header.number),
    offsetof(struct Record, context),
    offsetof(struct Record, callback),
    offsetof(struct Record, id),
    offsetof(struct Record, flags),
    offsetof(struct Record, end),
    sizeof(struct Envelope), alignof(struct Envelope),
    offsetof(struct Envelope, tag),
    offsetof(struct Envelope, records),
    offsetof(struct Envelope, records[1]),
    offsetof(struct Envelope, records[1].id.sequence),
    offsetof(struct Envelope, end),
    sizeof(struct Record[2]), alignof(struct Record[2]),
    sizeof(long), alignof(long), sizeof(long long), alignof(long long),
    sizeof(void *), alignof(void *),
    sizeof(struct LongFields), alignof(struct LongFields),
    offsetof(struct LongFields, value),
    offsetof(struct LongFields, next),
    offsetof(struct LongFields, wide),
    offsetof(struct LongFields, address),
    sizeof(2147483648L), sizeof(0x80000000L), sizeof(4294967296UL)
};
