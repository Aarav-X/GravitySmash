import Foundation
import Testing
@testable import FreefallCore

@Test func gatewayProfileKeepsItsModelPortAndCredentialScopeTogether() throws {
    let magpie = try #require(GatewayPlanner.Profile(gateway: .magpie, model: " group/vision ", port: 3425))
    let otherPort = try #require(GatewayPlanner.Profile(gateway: .magpie, model: magpie.model, port: 4325))
    let ccSwitch = try #require(GatewayPlanner.Profile(gateway: .ccSwitch, model: "claude-sonnet-5", port: 15721))
    #expect(magpie.checkArguments == ["gateway-check", "--provider", "magpie:group/vision", "--gateway-port", "3425"])
    #expect(magpie.tokenAccount != otherPort.tokenAccount)
    #expect(ccSwitch.tokenAccount == nil)
    #expect(BrainLaunch.spec(provider: ccSwitch.gateway.rawValue, model: ccSwitch.model) == ccSwitch.spec)
    #expect(GatewayPlanner.Profile(gateway: .magpie, model: "bad model", port: 3425) == nil)
    #expect(GatewayPlanner.Profile(gateway: .magpie, model: "group/vision", port: 65536) == nil)
    #expect(GatewayPlanner.Check.read(Data(#"{"result":"auth"}"#.utf8)) == .auth)
    #expect(GatewayPlanner.Check.read(Data(#"{"result":"anything-else"}"#.utf8)) == .unavailable)
}
