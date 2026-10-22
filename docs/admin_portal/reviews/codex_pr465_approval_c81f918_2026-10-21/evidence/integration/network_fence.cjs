const net = require('net');
const dgram = require('dgram');
const deny = () => { throw new Error('Review blocks live network'); };
net.Socket.prototype.connect = deny;
dgram.Socket.prototype.send = deny;
global.fetch = deny;
